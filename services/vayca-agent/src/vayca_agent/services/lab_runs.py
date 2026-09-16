"""Durable hosted Lab queue; API callers authorize workspace/owner access.

Admission reservations are conservative capacity holds, never measured model cost.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable, Collection
from contextlib import asynccontextmanager, nullcontext
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import (
    func,
    select,
    text,
)
from sqlalchemy.orm import aliased

from vayca_agent.db.lab_runs import LabRun
from vayca_agent.lab.models import GeneratedCaseConfig
from vayca_agent.lab.runner import run_batch, run_case
from vayca_agent.lab.scenario import FixtureValidationError, load_reference_bundle
from vayca_agent.lab.trace import json_safe
from vayca_agent.services.agent_lab import LAB_TENANT_ID, AgentLab
from vayca_agent.services.evaluation_budget import EvaluationBudgetExceeded, evaluation_budget_scope
from vayca_agent.services.lab_evidence import release_versions
from vayca_agent.services.modeling import ModelRouter, ModelTier

TERMINAL_STATUSES = frozenset(
    {"completed", "failed", "skipped", "timeout", "interrupted", "invalid_fixture"}
)
DEFAULT_RESERVATION_USD = Decimal("0.10")
CASE_TIMEOUT_SECONDS = 60


def _view(row: LabRun, *, artifacts: bool = True) -> dict[str, Any]:
    result = {
        key: json_safe(getattr(row, key))
        for key in (
            "id",
            "workspace_id",
            "owner_id",
            "visibility",
            "kind",
            "mode",
            "model",
            "status",
            "configuration",
            "session_id",
            "created_at",
            "updated_at",
            "started_at",
            "finished_at",
            "lease_expires_at",
            "admission_date",
            "reservation_usd",
        )
    }
    result["latency_ms"] = (
        max(0, round((row.finished_at - row.started_at).total_seconds() * 1000))
        if row.started_at is not None and row.finished_at is not None
        else None
    )
    result["model_calls"] = row.artifacts.get("model_calls")
    if artifacts:
        result["artifacts"] = row.artifacts
    return result


class LabRuns:
    """One service per sequential worker runtime; reads do not enforce account roles."""

    def __init__(
        self,
        session_factory: Callable[[], Any],
        *,
        allowed_models: Collection[str],
        daily_limit_usd: Decimal | str = "1.00",
        reservation_usd: Decimal | str = DEFAULT_RESERVATION_USD,
    ) -> None:
        self.session_factory = session_factory
        self.allowed_models = frozenset(allowed_models)
        self.daily_limit_usd = Decimal(str(daily_limit_usd))
        self.reservation_usd = Decimal(str(reservation_usd))
        if not self.daily_limit_usd.is_finite() or not 0 <= self.daily_limit_usd <= 1000:
            raise ValueError("daily_limit_usd must be between 0 and 1000")
        if (
            not self.reservation_usd.is_finite()
            or not Decimal("0.000001") <= self.reservation_usd <= 100
        ):
            raise ValueError("reservation_usd must be between 0.000001 and 100")

    @staticmethod
    async def _lock(session: Any, key: str) -> None:
        if session.get_bind().dialect.name == "postgresql":
            await session.execute(
                text("SELECT pg_advisory_xact_lock(hashtext(:key))"), {"key": key}
            )

    async def _reserve(self, session: Any, amount: Decimal, day: date) -> None:
        # One global Lab allowance covers every workspace and Cloud Run execution.
        await self._lock(session, f"vayca-lab-runs-admission:{day}")
        held = await session.scalar(
            select(func.coalesce(func.sum(LabRun.reservation_usd), 0)).where(
                LabRun.admission_date == day
            )
        )
        if Decimal(str(held)) + amount > self.daily_limit_usd:
            raise EvaluationBudgetExceeded("daily Lab run admission allowance exhausted")

    async def create_run(
        self,
        *,
        workspace_id: UUID,
        owner_id: UUID,
        kind: str,
        mode: str,
        configuration: dict[str, Any],
        model: str | None = None,
        visibility: str = "personal",
    ) -> dict[str, Any]:
        if visibility not in {"personal", "team"} or mode not in {"offline", "live"}:
            raise ValueError("invalid visibility or mode")
        if kind not in {"planning", "replanning", "batch"}:
            raise ValueError("invalid run kind")
        if mode == "live" and model not in self.allowed_models:
            raise ValueError("model is not server-allowlisted")
        config = json.loads(json.dumps(configuration, allow_nan=False))
        session_id = None
        count = 1
        if kind == "planning":
            if set(config) - {"message", "session_id"}:
                raise ValueError("planning accepts message and optional session_id")
            message = config.get("message")
            if not isinstance(message, str) or not message.strip() or len(message) > 16000:
                raise ValueError("message must contain 1–16000 characters")
            if config.get("session_id"):
                session_id = UUID(str(config["session_id"]))
        elif kind == "batch":
            generated = GeneratedCaseConfig.model_validate(config)
            config = generated.model_dump(mode="json")
            count = generated.count
        elif (
            set(config) - {"case_id"}
            or config.get("case_id", "delayed_arrival_001") != "delayed_arrival_001"
        ):
            raise ValueError("only the reference replanning case is supported")
        versions = await asyncio.to_thread(release_versions)
        async with self.session_factory() as session, session.begin():
            if session_id is not None:
                previous = await session.scalar(
                    select(LabRun.id)
                    .where(
                        LabRun.workspace_id == workspace_id,
                        LabRun.owner_id == owner_id,
                        LabRun.session_id == session_id,
                        LabRun.kind == "planning",
                        LabRun.mode == mode,
                        LabRun.status == "completed",
                    )
                    .limit(1)
                )
                if previous is None:
                    raise ValueError("followup requires an owned completed session in this mode")
            amount = self.reservation_usd * count if mode == "live" else Decimal("0")
            day = datetime.now(UTC).date() if mode == "live" else None
            if day is not None:
                await self._reserve(session, amount, day)
            row = LabRun(
                workspace_id=workspace_id,
                owner_id=owner_id,
                visibility=visibility,
                kind=kind,
                mode=mode,
                model=model if mode == "live" else None,
                configuration=config,
                session_id=session_id,
                reservation_usd=amount,
                admission_date=day,
                artifacts={"cost": None, "cost_status": "unavailable", "versions": versions},
            )
            session.add(row)
            await session.flush()
            result = _view(row)
        return result

    async def get_run(self, *, workspace_id: UUID, run_id: UUID) -> dict[str, Any] | None:
        await self.recover_stale(workspace_id=workspace_id, run_id=run_id, limit=1)
        async with self.session_factory() as session:
            row = await session.scalar(
                select(LabRun).where(LabRun.workspace_id == workspace_id, LabRun.id == run_id)
            )
            return _view(row) if row is not None else None

    async def list_runs(
        self,
        *,
        workspace_id: UUID,
        owner_id: UUID | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        if not 1 <= limit <= 100 or offset < 0:
            raise ValueError("limit must be 1–100 and offset non-negative")
        await self.recover_stale(workspace_id=workspace_id, owner_id=owner_id)
        query = select(LabRun).where(LabRun.workspace_id == workspace_id)
        if owner_id is not None:
            query = query.where(LabRun.owner_id == owner_id)
        async with self.session_factory() as session:
            rows = await session.scalars(
                query.order_by(LabRun.created_at.desc(), LabRun.id.desc())
                .limit(limit)
                .offset(offset)
            )
            return [_view(row, artifacts=False) for row in rows]

    async def recover_stale(
        self,
        *,
        limit: int = 100,
        workspace_id: UUID | None = None,
        owner_id: UUID | None = None,
        run_id: UUID | None = None,
    ) -> int:
        if not 1 <= limit <= 100:
            raise ValueError("recovery limit must be 1–100")
        query = select(LabRun).where(
            LabRun.status == "running", LabRun.lease_expires_at <= datetime.now(UTC)
        )
        if workspace_id is not None:
            query = query.where(LabRun.workspace_id == workspace_id)
        if owner_id is not None:
            query = query.where(LabRun.owner_id == owner_id)
        if run_id is not None:
            query = query.where(LabRun.id == run_id)
        async with self.session_factory() as session, session.begin():
            rows = list(
                await session.scalars(
                    query.order_by(LabRun.lease_expires_at)
                    .limit(limit)
                    .with_for_update(skip_locked=True)
                )
            )
            for row in rows:
                row.artifacts = {**row.artifacts, "error_code": "LEASE_EXPIRED"}
            await session.flush()
            for row in rows:
                row.status, row.finished_at, row.claim_token = "timeout", datetime.now(UTC), None
            return len(rows)

    async def _claim(self) -> LabRun | None:
        async with self.session_factory() as session, session.begin():
            # Brief queue lock serializes same-session checks; no lock spans paid work.
            await self._lock(session, "vayca-lab-runs-claim")
            other = aliased(LabRun)
            busy = (
                select(other.id)
                .where(other.session_id == LabRun.session_id, other.status == "running")
                .exists()
            )
            row = await session.scalar(
                select(LabRun)
                .where(LabRun.status == "queued", ~busy)
                .order_by(LabRun.created_at, LabRun.id)
                .limit(1)
                .with_for_update(skip_locked=True)
            )
            if row is None:
                return None
            now = datetime.now(UTC)
            if row.mode == "live" and row.admission_date != now.date():
                try:
                    await self._reserve(session, row.reservation_usd, now.date())
                except EvaluationBudgetExceeded:
                    row.artifacts = {**row.artifacts, "error_code": "ADMISSION_EXHAUSTED"}
                    await session.flush()
                    row.status, row.finished_at = "skipped", now
                    return row
                row.admission_date = now.date()
            row.status, row.started_at, row.claim_token = "running", now, uuid4()
            row.lease_expires_at = now + timedelta(seconds=self._timeout(row) + 30)
            await session.flush()
            return row

    @staticmethod
    def _timeout(row: LabRun) -> int:
        count = int(row.configuration.get("count", 1)) if row.kind == "batch" else 1
        return CASE_TIMEOUT_SECONDS * min(max(count, 1), 10)

    async def _save(self, row: LabRun, artifacts: dict[str, Any]) -> bool:
        async with self.session_factory() as session, session.begin():
            current = await session.scalar(
                select(LabRun)
                .where(
                    LabRun.id == row.id,
                    LabRun.status == "running",
                    LabRun.claim_token == row.claim_token,
                    LabRun.lease_expires_at > datetime.now(UTC),
                )
                .with_for_update()
            )
            if current is None:
                return False
            current.artifacts = json_safe(artifacts)
            current.session_id = row.session_id
            return True

    async def _finish(self, row: LabRun, status: str) -> None:
        if status not in TERMINAL_STATUSES:
            status = "failed"
        async with self.session_factory() as session, session.begin():
            current = await session.scalar(
                select(LabRun)
                .where(
                    LabRun.id == row.id,
                    LabRun.status == "running",
                    LabRun.claim_token == row.claim_token,
                    LabRun.lease_expires_at > datetime.now(UTC),
                )
                .with_for_update()
            )
            if current is not None:
                current.status, current.finished_at = status, datetime.now(UTC)
                current.claim_token = None

    async def drain_once(self, runtime: Any, *, limit: int = 10) -> dict[str, int]:
        if not 1 <= limit <= 10:
            raise ValueError("worker limit must be 1–10")
        await self.recover_stale()
        counts: dict[str, int] = {}
        for _ in range(limit):
            row = await self._claim()
            if row is None:
                break
            if row.status != "running":
                counts[row.status] = counts.get(row.status, 0) + 1
                continue
            artifacts = dict(row.artifacts)
            cancelled = False
            try:
                async with asyncio.timeout(self._timeout(row)):
                    if row.mode == "live" and row.model not in self.allowed_models:
                        status = "skipped"
                        artifacts["error_code"] = "MODEL_NOT_ALLOWED"
                    else:
                        if row.mode == "live":
                            lab = AgentLab(runtime)
                            async with lab._uow() as uow:
                                await lab._ensure_tenant(uow)
                        with (
                            evaluation_budget_scope(
                                self.session_factory, LAB_TENANT_ID, self.daily_limit_usd
                            )
                            if row.mode == "live"
                            else nullcontext()
                        ):
                            status, artifacts = await self._execute(runtime, row)
            except asyncio.CancelledError:
                status, cancelled = "interrupted", True
                artifacts["error_code"] = "WORKER_INTERRUPTED"
            except TimeoutError:
                status = "timeout"
                artifacts["error_code"] = "RUN_TIMEOUT"
            except FixtureValidationError:
                status = "invalid_fixture"
                artifacts["error_code"] = "INVALID_FIXTURE"
            except Exception:
                status = "failed"
                artifacts["error_code"] = "RUN_FAILED"
            artifacts = {**row.artifacts, **artifacts}
            if row.kind == "planning" and row.session_id and "view" not in artifacts:
                try:
                    artifacts["view"] = await AgentLab(runtime).view(row.session_id)
                except Exception:
                    artifacts["view_status"] = "unavailable"
            # Separate commits: final status never precedes durable artifact storage.
            if await self._save(row, artifacts):
                await self._finish(row, status)
            counts[status] = counts.get(status, 0) + 1
            if cancelled:
                raise asyncio.CancelledError
        return counts

    async def _execute(self, runtime: Any, row: LabRun) -> tuple[str, dict[str, Any]]:
        if row.kind == "planning":
            from vayca_agent.services.inbox import process

            lab = AgentLab(runtime, daily_model_budget_usd=self.daily_limit_usd)
            async with _planning_model(lab, row):
                if row.session_id is None:
                    created = await lab.create_session("live" if row.mode == "live" else "mock")
                    row.session_id = UUID(created["session_id"])
                    if not await self._save(row, row.artifacts):
                        return "interrupted", row.artifacts
                before = await lab.view(row.session_id)
                prior_run_ids = {run["run_id"] for run in before["runs"]}
                queued = await lab.send_message(
                    row.session_id,
                    row.configuration["message"],
                    external_message_id=f"lab-run:{row.id}",
                    evaluation_inline=True,
                )
                row.artifacts = {**row.artifacts, "work_id": str(queued["work_id"])}
                if not await self._save(row, row.artifacts):
                    return "interrupted", row.artifacts
                outcome = await process(
                    runtime, LAB_TENANT_ID, UUID(queued["work_id"]), evaluation_inline=True
                )
                view = await lab.view(row.session_id)
                current_runs = [run for run in view["runs"] if run["run_id"] not in prior_run_ids]
                model_calls = (
                    sum(run["model_calls"] for run in current_runs)
                    if current_runs
                    and all(
                        isinstance(run.get("model_calls"), int) and run["model_calls"] >= 0
                        for run in current_runs
                    )
                    else None
                )
                return (outcome if outcome in TERMINAL_STATUSES else "interrupted"), {
                    **row.artifacts,
                    "view": view,
                    "model_calls": model_calls,
                }
        with TemporaryDirectory(prefix="vayca-lab-run-") as directory:
            output = Path(directory)
            options = {
                "mode": "real" if row.mode == "live" else "offline",
                "model": row.model,
                "output_dir": output,
                "wall_clock_seconds": CASE_TIMEOUT_SECONDS,
            }
            try:
                if row.kind == "batch":
                    result = await run_batch(
                        GeneratedCaseConfig.model_validate(row.configuration), **options
                    )
                    statuses = {run.record.status for run in result.runs}
                    status = next(
                        (
                            value
                            for value in (
                                "interrupted",
                                "timeout",
                                "failed",
                                "invalid_fixture",
                                "skipped",
                            )
                            if value in statuses
                        ),
                        "completed",
                    )
                else:
                    bundle = load_reference_bundle()
                    row.artifacts = {
                        **row.artifacts,
                        "scenario": bundle.scenario.model_dump(mode="json"),
                    }
                    result = await run_case(
                        bundle.scenario, expectations=bundle.expectations, **options
                    )
                    status = result.record.status
            finally:
                row.artifacts = {**row.artifacts, "files": _read_artifacts(output)}
            return status, row.artifacts


def _read_artifacts(directory: Path) -> dict[str, Any]:
    files: dict[str, Any] = {}
    for path in sorted(directory.rglob("*")):
        if path.is_file() and path.suffix in {".json", ".jsonl", ".md"}:
            content = path.read_text(encoding="utf-8")
            files[str(path.relative_to(directory))] = (
                json.loads(content)
                if path.suffix == ".json"
                else [json.loads(line) for line in content.splitlines() if line.strip()]
                if path.suffix == ".jsonl"
                else content
            )
    return files


@asynccontextmanager
async def _planning_model(lab: AgentLab, row: LabRun):
    """Pin the existing router for this dedicated sequential worker invocation."""
    if row.mode != "live":
        yield
        return
    from vayca_agent.config import ModelFactory
    from vayca_agent.services.modeling import LangChainProvider, OpenAIProvider

    router = lab.coordinator.model_router
    providers = getattr(router, "providers", {})
    selected = next(
        (
            provider
            for provider in providers.values()
            if (getattr(provider, "model_id", None) or f"{provider.name}:{provider.model}")
            == row.model
        ),
        None,
    )
    owned = None
    client = getattr(lab.coordinator, "recommendation_client", None)
    if row.model.startswith("openai:") and client is not None:
        # Preserve native tool support using the runtime's existing no-retry client.
        selected = OpenAIProvider(client, row.model.partition(":")[2])
    if selected is None:
        settings = lab.runtime.settings.model_copy(update={"fast_model": row.model})
        owned = ModelFactory(settings).create("fast", max_tokens=2048, max_retries=0, timeout=20)
        selected = (
            owned
            if hasattr(owned, "generate_structured")
            else LangChainProvider(owned, name=row.model.partition(":")[0], model_id=row.model)
        )
    if router is None:
        raise ValueError("live planning requires the configured runtime router")
    pinned = _PlanningRouter(selected, observer=router.observer)
    recommendation_provider = lab.coordinator.recommendation_provider
    planning_model = lab.coordinator.planning_model
    lab.coordinator.model_router = pinned
    lab.coordinator.planning_model = selected
    lab.coordinator.recommendation_provider = selected
    try:
        yield
    finally:
        row.artifacts = {
            **row.artifacts,
            "model_calls": pinned.calls,
            "tool_call_reservations": pinned.tools,
        }
        lab.coordinator.model_router = router
        lab.coordinator.planning_model = planning_model
        lab.coordinator.recommendation_provider = recommendation_provider
        if owned is not None and callable(getattr(owned, "aclose", None)):
            await owned.aclose()


class _PlanningRouter(ModelRouter):
    """Pin and bound the existing router without wrapping provider budget hooks."""

    def __init__(self, provider: Any, *, observer: Any = None) -> None:
        super().__init__({ModelTier.FAST: provider}, observer=observer)
        self.calls, self.tools, self.failed = 0, 0, False

    async def _invoke(self, request: Any, *, structured: bool, verify: Any = None) -> Any:
        if self.failed or self.calls >= 20:
            raise ValueError("planning model call limit reached or earlier call failed")
        requested_tools = (
            int(request.metadata.get("max_tool_calls", 1)) if request.tool_definitions else 0
        )
        if requested_tools < 0 or self.tools + requested_tools > 20:
            raise ValueError("planning tool call limit reached")
        if requested_tools and not structured:
            raise ValueError("tool-bearing planning requests require the bounded structured path")
        self.calls += 1
        self.tools += requested_tools
        request = replace(
            request,
            provider_override=None,
            metadata={**request.metadata, "max_tool_calls": requested_tools},
        )
        try:
            call = super().generate_structured if structured else super().generate
            response = await call(request, initial_tier=ModelTier.FAST, verify=verify)
            self.failed = bool(response.error)
            return response
        except BaseException:
            self.failed = True
            raise

    async def generate(self, request: Any, *, verify: Any = None, initial_tier: Any = None) -> Any:
        return await self._invoke(request, structured=False, verify=verify)

    async def generate_structured(
        self, request: Any, *, verify: Any = None, initial_tier: Any = None
    ) -> Any:
        return await self._invoke(request, structured=True, verify=verify)
