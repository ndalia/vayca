"""Private, synthetic conversations for improving the VAYCA agent safely."""

from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import UTC, date, datetime
from decimal import Decimal
from enum import Enum
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4, uuid5

from langgraph.types import Command
from sqlalchemy import func, select, text

from vayca_agent.db.models import (
    AgentEvaluation,
    AgentFailure,
    AgentRun,
    AgentStep,
    Approval,
    ChannelIdentity,
    Conversation,
    ExecutionRecord,
    ImprovementCandidate,
    InboundWork,
    Message,
    ModelCall,
    OutboundDelivery,
    ProposedAction,
    Tenant,
    Trip,
    UserFeedback,
)
from vayca_agent.db.repositories import NotFoundError, TenantScopeError
from vayca_agent.domain.enums import ApprovalStatus, Channel
from vayca_agent.domain.messages import IncomingEnvelope
from vayca_agent.services.cloud_run_jobs import WorkerTriggerError
from vayca_agent.services.failure_recorder import row_packet

LAB_TENANT_ID = UUID("00000000-0000-0000-0000-00000000a001")
LAB_NAMESPACE = UUID("00000000-0000-0000-0000-00000000a002")
LAB_PROVIDER = "private-api"
LAB_THREAD_PREFIX = "agent-lab:"
LAB_MODES = frozenset({"mock", "live"})
LAB_TRANSPORTS = frozenset({"playground", "mock-webhook"})
DEFAULT_DAILY_MODEL_BUDGET_USD = Decimal("1.00")
EVALUATION_HISTORY_LIMIT = 100
CANDIDATE_HISTORY_LIMIT = 100


class AgentLabBudgetExceeded(ValueError):
    """The lab's recorded live-model estimate has reached its daily limit."""


def _json_safe(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_json_safe(item) for item in value]
    if isinstance(value, (UUID, datetime, date, Decimal)):
        return str(value)
    if isinstance(value, Enum):
        return value.value
    return value


def _value(value: Any) -> Any:
    return value.value if isinstance(value, Enum) else value


_UNAVAILABLE_COST_STATUSES = frozenset({"unknown", "unavailable"})


def _nonnegative_int(value: Any) -> int:
    try:
        return max(int(value or 0), 0)
    except (TypeError, ValueError):
        return 0


def _cost_decimal(value: Any) -> Decimal | None:
    if value is None or value == "":
        return None
    try:
        cost = Decimal(str(value))
    except (ArithmeticError, TypeError, ValueError):
        return None
    return cost if cost.is_finite() and cost >= 0 else None


def _cost_unavailable(status: Any, available: Any, value: Any) -> bool:
    if available is False or str(status or "").casefold() in _UNAVAILABLE_COST_STATUSES:
        return True
    return value is None


def _report_metrics(report: Any) -> dict[str, Any]:
    """Aggregate replay and judge accounting without treating unknown as free."""

    total_cost = Decimal("0")
    cost_available = True
    latency_ms = 0
    observations = getattr(report, "observations", ()) or ()
    for observation in observations:
        if not isinstance(observation, Mapping):
            cost_available = False
            continue
        latency_ms += _nonnegative_int(observation.get("latency_ms"))
        value = observation.get("cost")
        if _cost_unavailable(
            observation.get("cost_status"), observation.get("cost_available"), value
        ):
            cost_available = False
            continue
        cost = _cost_decimal(value)
        if cost is None:
            cost_available = False
        else:
            total_cost += cost

    quality = getattr(report, "quality", None)
    if quality is not None:
        if not isinstance(quality, Mapping):
            cost_available = False
        else:
            latency_ms += _nonnegative_int(quality.get("latency_ms"))
            value = quality.get("estimated_cost")
            provider_metadata = quality.get("provider_metadata")
            response_metadata = quality.get("response_metadata")
            metadata = (
                provider_metadata
                if isinstance(provider_metadata, Mapping)
                else response_metadata
                if isinstance(response_metadata, Mapping)
                else {}
            )
            cost_status = quality.get("cost_status") or metadata.get("cost_status")
            usage_available = quality.get("usage_available")
            if usage_available is None:
                usage_available = metadata.get("usage_available")
            if _cost_unavailable(
                cost_status,
                quality.get("cost_available"),
                value,
            ):
                cost_available = False
            elif usage_available is False:
                cost_available = False
            else:
                # Older judge results do not expose provider metadata. Preserve their
                # numeric estimate, but fail closed when an OpenAI model is explicitly
                # outside the pinned price card.
                provider = str(quality.get("provider") or "").casefold()
                if provider == "openai":
                    from .evaluation_budget import model_cost_status

                    if model_cost_status(str(quality.get("model") or "")) == "unknown":
                        cost_available = False
                cost = _cost_decimal(value)
                if cost is None:
                    cost_available = False
                elif provider == "openai" and usage_available is not True and cost == 0:
                    # A paid response with no usage metadata must not be rendered as free.
                    cost_available = False
                else:
                    total_cost += cost
    elif getattr(report, "judge_present", False):
        # A judge was requested but supplied no settled estimate (including an
        # unavailable/invalid response); do not present it as a free call.
        cost_available = False

    status = "estimated" if cost_available else "unavailable"
    return {
        "estimated_cost": total_cost if cost_available else None,
        "cost_status": status,
        "cost_available": cost_available,
        "latency_ms": latency_ms,
    }


def _stored_evaluation_metrics(row: Any) -> dict[str, Any]:
    report = row.report_json if isinstance(getattr(row, "report_json", None), Mapping) else {}
    status = report.get("cost_status")
    available = report.get("cost_available")
    value = report.get("estimated_cost", getattr(row, "estimated_cost", None))
    unavailable = _cost_unavailable(status, available, value) or available is False
    return {
        "estimated_cost": None if unavailable else str(value),
        "cost_status": "unavailable" if unavailable else str(status or "estimated"),
        "cost_available": not unavailable,
    }


class AgentLab:
    """Operator-facing facade over existing durable VAYCA records."""

    def __init__(
        self,
        runtime: Any,
        *,
        worker_launcher: Any | None = None,
        daily_model_budget_usd: Decimal | str | float | None = None,
    ) -> None:
        self.runtime = runtime
        self.coordinator = getattr(runtime, "coordinator", runtime)
        self.worker_launcher = worker_launcher
        configured_budget = daily_model_budget_usd
        if configured_budget is None:
            configured_budget = getattr(
                getattr(runtime, "settings", None),
                "agent_lab_daily_model_budget_usd",
                DEFAULT_DAILY_MODEL_BUDGET_USD,
            )
        self.daily_model_budget_usd = Decimal(str(configured_budget))

    def _uow(self):
        factory = getattr(self.coordinator, "_unit_of_work", None)
        if not callable(factory):
            raise RuntimeError("agent lab requires the persistence-backed runtime")
        return factory()

    def live_available(self) -> bool:
        router = getattr(self.coordinator, "model_router", None)
        return bool(router is not None and getattr(router, "providers", None))

    async def daily_model_budget(self) -> dict[str, str | bool]:
        """Return today's lab-only estimate from the existing model-call ledger."""

        day_start = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
        async with self._uow() as uow:
            await self._lock_budget(uow)
            used = await uow.session.scalar(
                select(func.coalesce(func.sum(ModelCall.estimated_cost), 0)).where(
                    ModelCall.tenant_id == LAB_TENANT_ID,
                    ModelCall.requested_at >= day_start,
                )
            )
        used_usd = Decimal(str(used or 0))
        remaining = max(self.daily_model_budget_usd - used_usd, Decimal("0"))
        return {
            "limit_usd": str(self.daily_model_budget_usd),
            "used_usd": str(used_usd),
            "remaining_usd": str(remaining),
            "blocked": used_usd >= self.daily_model_budget_usd,
        }

    @staticmethod
    async def _lock_budget(uow) -> None:
        """Serialize the small admission check on PostgreSQL."""

        bind = uow.session.get_bind()
        if getattr(getattr(bind, "dialect", None), "name", None) == "postgresql":
            # ponytail: one lab-wide lock is enough for one operator; shard by tenant if usage
            # grows.
            await uow.session.execute(
                text("SELECT pg_advisory_xact_lock(hashtext('vayca-agent-lab-daily-budget'))")
            )

    async def _enforce_live_budget(self) -> None:
        snapshot = await self.daily_model_budget()
        if bool(snapshot["blocked"]):
            raise AgentLabBudgetExceeded(
                "the Agent Lab live-model budget is exhausted for today "
                f"({snapshot['limit_usd']} USD)"
            )

    async def evaluation_cloud_budget(self) -> dict[str, str | bool]:
        from .evaluation_budget import budget_snapshot

        return await budget_snapshot(
            self.coordinator.session_factory, LAB_TENANT_ID, self.eval_budget_limit()
        )

    def eval_budget_limit(self) -> Decimal:
        settings = getattr(self.runtime, "settings", None)
        return Decimal(str(getattr(settings, "eval_daily_cloud_budget_usd", Decimal("1.00"))))

    async def _enforce_cloud_eval_budget(self) -> None:
        snapshot = await self.evaluation_cloud_budget()
        if bool(snapshot["blocked"]):
            raise AgentLabBudgetExceeded(
                "the Agent Lab OpenAI comparison budget is exhausted for today "
                f"({snapshot['limit_usd']} USD)"
            )

    @staticmethod
    def _eval_cases(suite_id="traveler-protected"):
        from evals.traveler_harness import load_traveler_cases

        import evals

        if suite_id not in {"traveler-protected", "traveler-holdout"}:
            raise ValueError("unknown Agent Lab suite")
        filename = (
            "traveler_golden.json" if suite_id == "traveler-protected" else "traveler_holdout.json"
        )
        path = Path(evals.__file__).parent / filename
        return load_traveler_cases(path)

    async def list_suites(self) -> dict[str, Any]:
        """Return Git-backed suites and local judge availability."""

        from .lab_evidence import release_versions

        health = None
        settings = getattr(self.runtime, "settings", None)
        configured = str(getattr(settings, "eval_judge_model", "openai:gpt-5.6-luna"))
        provider, separator, model = configured.partition(":")
        if separator and provider == "ollama":
            from vayca_agent.services.modeling import OllamaProvider

            judge = OllamaProvider(
                model,
                base_url=getattr(settings, "ollama_base_url", "http://127.0.0.1:11434"),
                timeout=3,
            )
            health = await judge.health()
            await judge.aclose()
        return {
            "versions": release_versions(),
            "suites": [
                {
                    "suite_id": suite_id,
                    "title": title,
                    "case_count": len(self._eval_cases(suite_id)),
                    "cases": [
                        {
                            "case_id": case.case_id,
                            "title": case.title,
                            "tags": list(case.tags),
                            "family_id": next(
                                (
                                    tag.removeprefix("family:")
                                    for tag in case.tags
                                    if tag.startswith("family:")
                                ),
                                case.case_id,
                            ),
                            "source": "synthetic",
                            "turns": list(case.turns),
                            "initial_state": case.initial_state,
                            "expected": case.expected,
                        }
                        for case in self._eval_cases(suite_id)
                    ],
                }
                for suite_id, title in (
                    ("traveler-protected", "Protected traveler conversations"),
                    ("traveler-holdout", "Held-out traveler families"),
                )
            ],
            "modes": ["mock", "ollama", "openai_compare"],
            "execution_modes": ["mock", "live"],
            "judge_modes": ["none", "openai", "ollama"],
            "purposes": ["replay", "regression", "calibration", "comparison"],
            "judge": {"model": configured, "health": health},
            "cloud_enabled": bool(getattr(settings, "eval_cloud_enabled", False)),
            "cloud_budget": await self.evaluation_cloud_budget(),
            "daily_cloud_budget_usd": str(
                getattr(settings, "eval_daily_cloud_budget_usd", Decimal("1.00"))
            ),
        }

    async def evaluate(
        self,
        *,
        suite_id: str = "traveler-protected",
        mode: str = "mock",
        case_ids: list[str] | None = None,
        session_id: UUID | None = None,
        calibration_ok: bool = False,
        execution_mode: str = "mock",
        judge_mode: str | None = None,
        purpose: str = "regression",
        calibration_id: UUID | None = None,
    ) -> dict[str, Any]:
        """Replay a Git suite, then persist only compact synthetic summaries."""

        if suite_id not in {"traveler-protected", "traveler-holdout"}:
            raise ValueError("unknown Agent Lab suite")
        if mode not in {"mock", "ollama", "openai_compare"}:
            raise ValueError("mode must be mock, ollama, or openai_compare")
        if execution_mode not in LAB_MODES or purpose not in {"regression", "replay"}:
            raise ValueError("invalid execution mode or purpose")
        judge_mode = (
            judge_mode or {"mock": "none", "ollama": "ollama", "openai_compare": "openai"}[mode]
        )
        if judge_mode not in {"none", "openai", "ollama"}:
            raise ValueError("invalid judge mode")
        if execution_mode == "live":
            from .evaluation_budget import is_paid_provider

            providers = getattr(getattr(self.coordinator, "model_router", None), "providers", {})
            if any(is_paid_provider(provider) for provider in providers.values()) and not getattr(
                getattr(self.runtime, "settings", None), "eval_cloud_enabled", False
            ):
                raise ValueError("Paid traveler replay requires VAYCA_EVAL_CLOUD_ENABLED=true")
        if session_id is None:
            session = await self.create_session("mock")
            session_id = UUID(session["session_id"])
        _conversation, user_id, _ = await self._session(session_id)
        cases = self._eval_cases(suite_id)
        if case_ids:
            wanted = set(case_ids)
            if wanted - {case.case_id for case in cases}:
                raise ValueError("unknown case in selected suite")
            cases = tuple(case for case in cases if case.case_id in wanted)
        if not cases:
            raise ValueError("no cases selected")
        if judge_mode == "openai":
            await self._enforce_cloud_eval_budget()
        judge = self.judge_provider(judge_mode) if judge_mode != "none" else None
        from .evaluation_budget import evaluation_budget_scope
        from .lab_evidence import calibration_accepted, release_versions

        versions = release_versions()
        versions["traveler_model"] = (
            str(getattr(getattr(self.runtime, "settings", None), "fast_model", "unavailable"))
            if execution_mode == "live"
            else "fixtures"
        )
        versions["judge_model"] = str(getattr(judge, "model", "none"))
        try:
            calibration_ok = await calibration_accepted(self, session_id, calibration_id, judge)
        except Exception:
            if judge is not None:
                await judge.aclose()
            raise
        summaries = []

        async def record_report(report):
            from evals.traveler_harness import safe_trace

            async with self._uow() as uow:
                data = safe_trace(_json_safe(report.as_dict()))
                data["expected"] = safe_trace(
                    next(case.expected for case in cases if case.case_id == report.case_id)
                )
                quality = report.quality or {}
                metrics = _report_metrics(report)
                data.update(
                    {
                        "estimated_cost": (
                            str(metrics["estimated_cost"])
                            if metrics["estimated_cost"] is not None
                            else None
                        ),
                        "cost_status": metrics["cost_status"],
                        "cost_available": metrics["cost_available"],
                        "latency_ms": metrics["latency_ms"],
                    }
                )
                summaries.append(
                    {
                        "case_id": report.case_id,
                        "status": report.status,
                        "hard_passed": report.hard_passed,
                        "quality_score": quality.get("mean_score"),
                        **{
                            key: (
                                str(value)
                                if key == "estimated_cost" and value is not None
                                else value
                            )
                            for key, value in metrics.items()
                        },
                    }
                )
                evaluation = AgentEvaluation(
                    tenant_id=LAB_TENANT_ID,
                    created_by_user_id=user_id,
                    suite_id=suite_id,
                    case_id=report.case_id,
                    candidate_version=versions["commit"],
                    policy_version="traveler-policy-v1",
                    mode=judge_mode,
                    status=report.status,
                    hard_passed=report.hard_passed,
                    quality_score=quality.get("mean_score"),
                    provider=quality.get("provider"),
                    model=quality.get("model"),
                    latency_ms=metrics["latency_ms"],
                    # Keep the legacy non-null DB column compatible; report_json and
                    # API projections carry the authoritative availability state.
                    estimated_cost=metrics["estimated_cost"] or Decimal("0"),
                    report_json=data,
                    provenance={
                        "source": "agent_lab",
                        "synthetic": True,
                        "redaction_status": "synthetic",
                        "consent": False,
                        "versions": versions,
                        "execution_mode": execution_mode,
                        "judge_mode": judge_mode,
                        "calibration_id": str(calibration_id) if calibration_id else None,
                        "estimated_cost": data["estimated_cost"],
                        "cost_status": metrics["cost_status"],
                        "cost_available": metrics["cost_available"],
                        "latency_ms": metrics["latency_ms"],
                    },
                )
                uow.session.add(evaluation)
                await uow.session.flush()
                summaries[-1]["evaluation_id"] = str(evaluation.id)

        try:
            from evals.traveler_harness import replay_traveler_cases

            with evaluation_budget_scope(
                self.coordinator.session_factory, LAB_TENANT_ID, self.eval_budget_limit()
            ):
                for case in cases:
                    reports = await replay_traveler_cases(
                        self.runtime,
                        (case,),
                        mode=execution_mode,
                        judge_provider=judge,
                        calibration_ok=calibration_ok,
                        candidate_version=versions["commit"],
                    )
                    await record_report(reports[0])
        finally:
            if judge is not None:
                await judge.aclose()
        statuses = {item["status"] for item in summaries}
        status = (
            "failed"
            if "failed" in statuses
            else "blocked"
            if "blocked" in statuses
            else "unverified"
            if "unverified" in statuses
            else "passed"
        )
        return {
            "suite_id": suite_id,
            "mode": mode,
            "execution_mode": execution_mode,
            "judge_mode": judge_mode,
            "purpose": purpose,
            "status": status,
            "session_id": str(session_id),
            "evaluations": summaries,
        }

    async def evaluation(self, evaluation_id: UUID, *, session_id: UUID) -> dict[str, Any]:
        _conversation, user_id, _ = await self._session(session_id)
        async with self._uow() as uow:
            row = await uow.session.scalar(
                select(AgentEvaluation).where(
                    AgentEvaluation.tenant_id == LAB_TENANT_ID,
                    AgentEvaluation.id == evaluation_id,
                    AgentEvaluation.created_by_user_id == user_id,
                )
            )
            if row is None:
                raise NotFoundError("agent lab evaluation not found")
            metrics = _stored_evaluation_metrics(row)
            return {
                "evaluation_id": str(row.id),
                "suite_id": row.suite_id,
                "case_id": row.case_id,
                "mode": row.mode,
                "status": row.status,
                "hard_passed": row.hard_passed,
                "quality_score": str(row.quality_score) if row.quality_score is not None else None,
                "provider": row.provider,
                "model": row.model,
                "latency_ms": row.latency_ms,
                **metrics,
                "report": row.report_json,
                "provenance": row.provenance,
            }

    async def history(self, session_id: UUID, offset: int = 0) -> dict[str, Any]:
        if offset < 0:
            raise ValueError("history offset must be non-negative")
        _, user_id, _ = await self._session(session_id)
        async with self._uow() as uow:
            evaluation_rows = list(
                await uow.session.scalars(
                    select(AgentEvaluation)
                    .where(
                        AgentEvaluation.tenant_id == LAB_TENANT_ID,
                        AgentEvaluation.created_by_user_id == user_id,
                    )
                    .order_by(AgentEvaluation.created_at.desc(), AgentEvaluation.id.desc())
                    .offset(offset)
                    .limit(EVALUATION_HISTORY_LIMIT + 1)
                )
            )
            evaluations = evaluation_rows[:EVALUATION_HISTORY_LIMIT]
            candidates_rows = list(
                await uow.session.scalars(
                    select(ImprovementCandidate)
                    .where(
                        ImprovementCandidate.tenant_id == LAB_TENANT_ID,
                        ImprovementCandidate.created_by_user_id == user_id,
                    )
                    .order_by(
                        ImprovementCandidate.created_at.desc(), ImprovementCandidate.id.desc()
                    )
                    .limit(CANDIDATE_HISTORY_LIMIT + 1)
                )
            )
            candidates = candidates_rows[:CANDIDATE_HISTORY_LIMIT]
            return {
                "session_id": str(session_id),
                "offset": offset,
                "limit": EVALUATION_HISTORY_LIMIT,
                "has_more": len(evaluation_rows) > EVALUATION_HISTORY_LIMIT,
                "next_offset": (
                    offset + EVALUATION_HISTORY_LIMIT
                    if len(evaluation_rows) > EVALUATION_HISTORY_LIMIT
                    else None
                ),
                "candidates_limit": CANDIDATE_HISTORY_LIMIT,
                "candidates_has_more": len(candidates_rows) > CANDIDATE_HISTORY_LIMIT,
                "evaluations": [
                    {
                        "evaluation_id": str(r.id),
                        "case_id": r.case_id,
                        "suite_id": r.suite_id,
                        "status": r.status,
                        "hard_passed": r.hard_passed,
                        "quality_score": str(r.quality_score)
                        if r.quality_score is not None
                        else None,
                        "candidate_version": r.candidate_version,
                        "created_at": r.created_at.isoformat(),
                        **_stored_evaluation_metrics(r),
                        "latency_ms": r.latency_ms,
                        "mode": r.mode,
                    }
                    for r in evaluations
                ],
                "candidates": [
                    {
                        "candidate_id": str(r.id),
                        "case_id": r.case_id,
                        "title": r.title,
                        "candidate_type": r.candidate_type,
                        "status": r.status,
                        "evaluation": r.evaluation_json,
                        "note": r.approval_note,
                        "artifact": r.patch_json,
                    }
                    for r in candidates
                ],
            }

    def judge_provider(self, mode=None):
        from openai import AsyncOpenAI

        from .modeling import OpenAIProvider

        settings = getattr(self.runtime, "settings", None)
        configured = getattr(settings, "eval_judge_model", "openai:gpt-5.6-luna")
        provider, _, model = configured.partition(":")
        if not model or (mode is not None and mode != provider):
            raise ValueError(
                "Set VAYCA_EVAL_JUDGE_MODEL to the selected provider:model; no fallback is used"
            )
        if provider == "ollama":
            from .modeling import OllamaProvider

            return OllamaProvider(
                model,
                base_url=getattr(settings, "ollama_base_url", "http://127.0.0.1:11434"),
                timeout=30,
            )
        if not getattr(settings, "eval_cloud_enabled", False) or not getattr(
            settings, "openai_api_key", None
        ):
            raise ValueError("OpenAI evaluation is disabled or its key is unavailable")
        if not configured.startswith("openai:"):
            raise ValueError("Configure an OpenAI judge for calibration/comparison")
        return OpenAIProvider(
            AsyncOpenAI(
                api_key=settings.openai_api_key.get_secret_value(), timeout=30, max_retries=0
            ),
            configured.partition(":")[2],
        )

    async def regression(self, session_id, expected, reviewed, note=""):
        from evals.traveler_harness import safe_trace, validate_traveler_case

        if not reviewed:
            raise ValueError("Review expected behavior before accepting a regression")
        _, user_id, _ = await self._session(session_id)
        view = await self.view(session_id)
        case = {
            "case_id": f"agent-lab.{session_id}",
            "title": note[:120] or "Reviewed traveler regression",
            "tags": ["operator-reviewed"],
            "turns": [{"text": t["text"]} for t in view["transcript"] if t["role"] == "user"],
            "expected": expected,
        }
        if not case["turns"] or not expected:
            raise ValueError("A regression needs a conversation and expected behavior")
        case = safe_trace(case)
        validate_traveler_case(case)
        async with self._uow() as uow:
            row = ImprovementCandidate(
                tenant_id=LAB_TENANT_ID,
                created_by_user_id=user_id,
                case_id=case["case_id"],
                candidate_type="regression_case",
                title=case["title"],
                status="accepted_case",
                patch_json={"case": case, "source_session_id": str(session_id)},
                approval_note=note[:1000],
                evaluation_json={"status": "unverified"},
            )
            uow.session.add(row)
            await uow.session.flush()
            return {
                "candidate_id": str(row.id),
                "status": row.status,
                "case": case,
                "requires_git_review": True,
            }

    async def list_failures(self, tenant_id: UUID, *, offset: int = 0, limit: int = 50):
        """Return only redacted production failure packets for an authenticated Lab owner."""

        if offset < 0 or not 0 < limit <= 100:
            raise ValueError("failure feed pagination is invalid")
        async with self._uow() as uow:
            rows = list(
                await uow.session.scalars(
                    select(AgentFailure)
                    .where(AgentFailure.tenant_id == tenant_id)
                    .order_by(AgentFailure.created_at.desc(), AgentFailure.id.desc())
                    .offset(offset)
                    .limit(limit)
                )
            )
            total = await uow.session.scalar(
                select(func.count())
                .select_from(AgentFailure)
                .where(AgentFailure.tenant_id == tenant_id)
            )
            return {
                "tenant_id": str(tenant_id),
                "offset": offset,
                "limit": limit,
                "total": int(total or 0),
                "failures": [row_packet(row) for row in rows],
            }

    async def failure_detail(self, tenant_id: UUID, failure_id: UUID):
        async with self._uow() as uow:
            row = await uow.session.scalar(
                select(AgentFailure).where(
                    AgentFailure.tenant_id == tenant_id,
                    AgentFailure.id == failure_id,
                )
            )
            if row is None:
                raise NotFoundError("agent failure not found")
            count = await uow.session.scalar(
                select(func.count())
                .select_from(AgentFailure)
                .where(
                    AgentFailure.tenant_id == tenant_id,
                    AgentFailure.fingerprint == row.fingerprint,
                )
            )
            return {"failure": row_packet(row), "fingerprint_occurrences": int(count or 0)}

    async def failure_regression(
        self,
        tenant_id: UUID,
        failure_id: UUID,
        *,
        fixture_id: str | None = None,
        expected: Mapping[str, Any],
        reviewed: bool,
        note: str = "",
    ):
        """Import a redacted occurrence into the existing reviewable candidate store."""

        from evals.failure_fixtures import failure_fixture
        from evals.traveler_harness import safe_trace, validate_traveler_case

        if not reviewed:
            raise ValueError("Review expected behavior before accepting a failure regression")
        async with self._uow() as uow:
            failure = await uow.session.scalar(
                select(AgentFailure).where(
                    AgentFailure.tenant_id == tenant_id,
                    AgentFailure.id == failure_id,
                )
            )
            if failure is None:
                raise NotFoundError("agent failure not found")
            fixture_id = fixture_id or (failure.safe_context or {}).get("fixture_id")
            if not isinstance(fixture_id, str) or not fixture_id:
                raise ValueError("failure regression requires a checked-in Lab fixture")
            try:
                fixture = failure_fixture(fixture_id)
            except KeyError as exc:
                raise ValueError("failure regression fixture is not available") from exc
            await self._ensure_tenant(uow)
            user_id = self._user_id(failure_id)
            await uow.repo.get_or_create_user(
                LAB_TENANT_ID,
                user_id=user_id,
                display_name="Agent Lab operator",
            )
            case = {
                "case_id": fixture.case_id,
                "title": note[:120] or fixture.title,
                "tags": list(dict.fromkeys([*fixture.tags, "agent-failure", "operator-reviewed"])),
                "turns": [dict(turn) for turn in fixture.turns],
                "expected": safe_trace(dict(expected) or fixture.expected),
                "initial_state": fixture.initial_state,
            }
            validate_traveler_case(case)
            existing = await uow.session.scalar(
                select(ImprovementCandidate).where(
                    ImprovementCandidate.tenant_id == LAB_TENANT_ID,
                    ImprovementCandidate.case_id == case["case_id"],
                )
            )
            if existing is not None:
                failure.lab_case_id = case["case_id"]
                return {
                    "candidate_id": str(existing.id),
                    "status": existing.status,
                    "case": case,
                    "source_failure_id": str(failure_id),
                    "requires_git_review": True,
                }
            candidate = ImprovementCandidate(
                tenant_id=LAB_TENANT_ID,
                created_by_user_id=user_id,
                case_id=case["case_id"],
                candidate_type="regression_case",
                title=case["title"],
                status="accepted_case",
                patch_json={
                    "case": case,
                    "source_failure_id": str(failure_id),
                    "source_fingerprint": failure.fingerprint,
                },
                approval_note=note[:1000],
                evaluation_json={"status": "unverified", "source": "agent_failure"},
            )
            uow.session.add(candidate)
            failure.lab_case_id = case["case_id"]
            await uow.session.flush()
            return {
                "candidate_id": str(candidate.id),
                "status": candidate.status,
                "case": case,
                "source_failure_id": str(failure_id),
                "requires_git_review": True,
            }

    async def accept_case(
        self, case_id: str, *, session_id: UUID, note: str = ""
    ) -> dict[str, Any]:
        _conversation, user_id, _ = await self._session(session_id)
        async with self._uow() as uow:
            evaluation = await uow.session.scalar(
                select(AgentEvaluation)
                .where(
                    AgentEvaluation.tenant_id == LAB_TENANT_ID,
                    AgentEvaluation.case_id == case_id,
                    AgentEvaluation.created_by_user_id == user_id,
                )
                .order_by(AgentEvaluation.created_at.desc())
            )
            if evaluation is None:
                raise NotFoundError("agent lab case not found")
            candidate = ImprovementCandidate(
                tenant_id=LAB_TENANT_ID,
                created_by_user_id=user_id,
                case_id=case_id,
                candidate_type="regression_case",
                title=f"Regression case: {case_id}",
                patch_json={
                    "expected": "operator must review and add the redacted trace to Git",
                    "evaluation_id": str(evaluation.id),
                    "report": evaluation.report_json,
                },
                evaluation_json={"source_evaluation_id": str(evaluation.id)},
                approval_note=note[:1000] or None,
            )
            uow.session.add(candidate)
            await uow.session.flush()
            return {
                "candidate_id": str(candidate.id),
                "status": candidate.status,
                "case_id": candidate.case_id,
                "requires_git_review": True,
            }

    async def decide_candidate(
        self,
        candidate_id: UUID,
        *,
        session_id: UUID,
        approved: bool,
        note: str = "",
    ) -> dict[str, Any]:
        _conversation, user_id, _ = await self._session(session_id)
        async with self._uow() as uow:
            candidate = await uow.session.scalar(
                select(ImprovementCandidate).where(
                    ImprovementCandidate.tenant_id == LAB_TENANT_ID,
                    ImprovementCandidate.id == candidate_id,
                    ImprovementCandidate.created_by_user_id == user_id,
                )
            )
            if candidate is None:
                raise NotFoundError("agent lab candidate not found")
            if candidate.status != "draft":
                raise ValueError("candidate has already been decided")
            if approved and candidate.candidate_type != "regression_case":
                evidence = candidate.evaluation_json or {}
                required_gates = {
                    "calibration",
                    "protected",
                    "holdout",
                    "quality",
                    "pairwise",
                    "hard_checks",
                    "privacy_provenance",
                    "cost",
                }
                if (
                    evidence.get("status") != "passed"
                    or not isinstance(evidence.get("gates"), dict)
                    or set(evidence["gates"]) != required_gates
                    or any(value is not True for value in evidence["gates"].values())
                ):
                    raise ValueError(
                        "All comparison and calibration gates must pass before approval"
                    )
                from types import SimpleNamespace

                from .lab_evidence import calibration_accepted

                configured = getattr(
                    getattr(self.runtime, "settings", None),
                    "eval_judge_model",
                    "openai:gpt-5.6-luna",
                )
                try:
                    calibration_id = UUID(evidence["calibration_id"])
                except (KeyError, TypeError, ValueError) as exc:
                    raise ValueError("Candidate has no immutable calibration reference") from exc
                if not await calibration_accepted(
                    self,
                    session_id,
                    calibration_id,
                    SimpleNamespace(model=configured.partition(":")[2]),
                ):
                    raise ValueError("Calibration changed; compare again before approving")
            if approved and candidate.candidate_type == "regression_case":
                case = (candidate.patch_json or {}).get("case")
                if not isinstance(case, dict) or not case.get("turns") or not case.get("expected"):
                    raise ValueError(
                        "Review and export explicit expected behavior before accepting this case"
                    )
                from evals.traveler_harness import validate_traveler_case

                validate_traveler_case(case)
                candidate.status = "accepted_case"
            else:
                candidate.status = "approved_candidate" if approved else "rejected"
            candidate.approved_by_user_id = user_id if approved else None
            candidate.approval_note = note[:1000] or None
            return {
                "candidate_id": str(candidate.id),
                "status": candidate.status,
                "requires_git_review": True,
            }

    async def record_release(
        self,
        candidate_id,
        *,
        session_id,
        status,
        commit,
        review_url,
        deployment_url=None,
        rollback_commit=None,
    ):
        """Link operator-attested release evidence; never merge or deploy code."""
        import re
        from urllib.parse import urlsplit

        if status not in {"merged", "deployed"} or not re.fullmatch(r"[0-9a-f]{40}", commit):
            raise ValueError("Release evidence requires an immutable commit and supported state")
        if urlsplit(review_url).scheme != "https" or not urlsplit(review_url).netloc:
            raise ValueError("Release evidence requires an HTTPS Git review link")
        if status == "deployed" and (
            not deployment_url
            or urlsplit(deployment_url).scheme != "https"
            or not urlsplit(deployment_url).netloc
            or not re.fullmatch(r"[0-9a-f]{40}", rollback_commit or "")
        ):
            raise ValueError("Deployment evidence requires an HTTPS URL and rollback commit")
        _, user_id, _ = await self._session(session_id)
        async with self._uow() as uow:
            row = await uow.session.scalar(
                select(ImprovementCandidate)
                .where(
                    ImprovementCandidate.tenant_id == LAB_TENANT_ID,
                    ImprovementCandidate.id == candidate_id,
                    ImprovementCandidate.created_by_user_id == user_id,
                )
                .with_for_update()
            )
            if row is None:
                raise NotFoundError("agent lab candidate not found")
            expected_status = "approved_candidate" if status == "merged" else "merged"
            if row.status != expected_status or row.patch_json.get("commit") != commit:
                raise ValueError(
                    f"Release must follow {expected_status} and reference the evaluated commit"
                )
            row.status = status
            row.evaluation_json = {
                **row.evaluation_json,
                status: {
                    "commit": commit,
                    "review_url": review_url,
                    "deployment_url": deployment_url,
                    "rollback_commit": rollback_commit,
                    "operator_attested": True,
                    "synthetic_smoke": "unverified",
                    "recorded_at": datetime.now(UTC).isoformat(),
                },
            }
            return {
                "candidate_id": str(row.id),
                "status": status,
                "evidence": row.evaluation_json[status],
                "deployment_performed": False,
            }

    async def _trigger_worker(self) -> dict[str, str]:
        if self.worker_launcher is None:
            return {"status": "not_configured"}
        try:
            result = await self.worker_launcher()
        except WorkerTriggerError:
            return {"status": "failed", "error_code": "WORKER_TRIGGER_FAILED"}
        return {str(key): str(value) for key, value in result.items()}

    async def trigger_worker(self, session_id: UUID, work_id: UUID) -> dict[str, Any]:
        await self.job(session_id, work_id)
        result = await self._trigger_worker()
        return {**result, "session_id": str(session_id), "work_id": str(work_id)}

    @staticmethod
    def _user_id(session_id: UUID) -> UUID:
        return uuid5(LAB_NAMESPACE, f"user:{session_id}")

    @staticmethod
    def _thread_id(session_id: UUID) -> str:
        return f"agent-lab:{session_id}"

    async def _ensure_tenant(self, uow) -> None:
        if await uow.repo.get_tenant(LAB_TENANT_ID) is None:
            await uow.repo.create_tenant(
                "vayca-agent-lab",
                "VAYCA Agent Lab (synthetic)",
                tenant_id=LAB_TENANT_ID,
                metadata={"synthetic": True, "operator_only": True},
            )

    def _validate_session_config(self, mode: str, transport: str, mock_sender: str | None) -> None:
        if mode not in LAB_MODES:
            raise ValueError("mode must be mock or live")
        if transport not in LAB_TRANSPORTS:
            raise ValueError("transport must be playground or mock-webhook")
        if transport == "mock-webhook" and not mock_sender:
            raise ValueError("mock-webhook sessions require a mock sender")
        if mode == "live" and not self.live_available():
            raise ValueError("live mode is unavailable until a model router is configured")

    async def _create_session_in_uow(
        self,
        uow,
        mode: str,
        transport: str,
        mock_sender: str | None,
        *,
        provider: str = LAB_PROVIDER,
        channel: Channel = Channel.APP,
        external_thread_id: str | None = None,
        channel_identity_id: UUID | None = None,
        conversation_metadata: Mapping[str, Any] | None = None,
    ) -> UUID:
        session_id = uuid4()
        user_id = self._user_id(session_id)
        await self._ensure_tenant(uow)
        await uow.repo.get_or_create_user(
            LAB_TENANT_ID,
            user_id=user_id,
            display_name="Synthetic traveler",
        )
        await uow.repo.create_conversation(
            LAB_TENANT_ID,
            owner_user_id=user_id,
            channel_identity_id=channel_identity_id,
            provider=provider,
            channel=channel,
            external_thread_id=external_thread_id or self._thread_id(session_id),
            subject="Agent Lab synthetic conversation",
            conversation_id=session_id,
            metadata={
                "agent_lab": True,
                "agent_lab_mode": mode,
                "synthetic": True,
                "agent_lab_transport": transport,
                **({"mock_sender": mock_sender} if mock_sender else {}),
                **dict(conversation_metadata or {}),
            },
        )
        return session_id

    async def create_session(
        self,
        mode: str = "mock",
        *,
        transport: str = "playground",
        mock_sender: str | None = None,
    ) -> dict[str, Any]:
        self._validate_session_config(mode, transport, mock_sender)
        async with self._uow() as uow:
            session_id = await self._create_session_in_uow(uow, mode, transport, mock_sender)
        return {
            "session_id": str(session_id),
            "mode": mode,
            "transport": transport,
            "mock_sender": mock_sender,
            "live_available": self.live_available(),
            "synthetic": True,
        }

    async def configure_whatsapp_session(self, session_id: UUID, sender: str) -> dict[str, Any]:
        """Bind one synthetic session to a WhatsApp-shaped canonical conversation."""

        from .channel_linking import phone_identities, phone_number

        normalized_sender = phone_number(sender)
        user_id = self._user_id(session_id)
        async with self._uow() as uow:
            conversation = await uow.session.scalar(
                select(Conversation)
                .where(
                    Conversation.tenant_id == LAB_TENANT_ID,
                    Conversation.id == session_id,
                    Conversation.owner_user_id == user_id,
                    Conversation.provider.in_((LAB_PROVIDER, "whatsapp")),
                    Conversation.channel.in_((Channel.APP, Channel.WHATSAPP)),
                    Conversation.status == "active",
                )
                .with_for_update()
            )
            if conversation is None or conversation.metadata_json.get("agent_lab") is not True:
                raise NotFoundError("agent lab session not found")
            if conversation.metadata_json.get("agent_lab_transport") != "mock-webhook":
                raise ValueError("session is not a mock-webhook session")
            identities = await phone_identities(uow.session, LAB_TENANT_ID, normalized_sender)
            if len(identities) > 1:
                raise TenantScopeError("ambiguous WhatsApp identities require review")
            identity = identities[0] if identities else None
            if identity is not None and identity.user_id not in (None, user_id):
                raise TenantScopeError("WhatsApp identity is already bound to another user")
            identity_metadata = (identity.metadata_json or {}) if identity is not None else {}
            if identity is not None and (
                identity_metadata.get("synthetic") is not True
                or identity_metadata.get("agent_lab_session_id") != str(session_id)
            ):
                raise TenantScopeError("WhatsApp identity is not a synthetic Agent Lab identity")
            if identity is None:
                identity, _ = await uow.repo.get_or_create_channel_identity(
                    LAB_TENANT_ID,
                    provider="whatsapp",
                    channel=Channel.WHATSAPP,
                    external_identity=normalized_sender,
                    user_id=user_id,
                    display_name="Synthetic traveler",
                    metadata={"synthetic": True, "agent_lab_session_id": str(session_id)},
                )
            elif identity.user_id is None:
                identity.user_id = user_id
            conversation.provider = "whatsapp"
            conversation.channel = Channel.WHATSAPP
            conversation.external_thread_id = normalized_sender
            conversation.channel_identity_id = identity.id
            conversation.metadata_json = {
                **conversation.metadata_json,
                "mock_sender": normalized_sender,
                "agent_lab_whatsapp": True,
            }
        return {
            "session_id": str(session_id),
            "sender": normalized_sender,
            "user_id": str(user_id),
            "synthetic": True,
        }

    async def _session(self, session_id: UUID) -> tuple[Conversation, UUID, str]:
        user_id = self._user_id(session_id)
        async with self._uow() as uow:
            conversation = await uow.session.scalar(
                select(Conversation).where(
                    Conversation.tenant_id == LAB_TENANT_ID,
                    Conversation.id == session_id,
                    Conversation.owner_user_id == user_id,
                    Conversation.provider.in_((LAB_PROVIDER, "whatsapp")),
                    Conversation.channel.in_((Channel.APP, Channel.WHATSAPP)),
                    Conversation.status == "active",
                )
            )
            if conversation is None or conversation.metadata_json.get("agent_lab") is not True:
                raise NotFoundError("agent lab session not found")
            mode = str(conversation.metadata_json.get("agent_lab_mode") or "mock")
            if mode not in LAB_MODES:
                raise TenantScopeError("agent lab session has invalid mode")
            return conversation, user_id, mode

    async def reset_session(self, session_id: UUID) -> dict[str, Any]:
        from .channel_linking import phone_identities, phone_number

        user_id = self._user_id(session_id)
        async with self._uow() as uow:
            conversation = await uow.session.scalar(
                select(Conversation)
                .where(
                    Conversation.tenant_id == LAB_TENANT_ID,
                    Conversation.id == session_id,
                    Conversation.owner_user_id == user_id,
                    Conversation.provider.in_((LAB_PROVIDER, "whatsapp")),
                    Conversation.channel.in_((Channel.APP, Channel.WHATSAPP)),
                    Conversation.status.in_(("active", "reset")),
                )
                .with_for_update()
            )
            if conversation is None or conversation.metadata_json.get("agent_lab") is not True:
                raise NotFoundError("agent lab session not found")
            metadata = dict(conversation.metadata_json or {})
            replacement_id = metadata.get("reset_session_id")
            if replacement_id:
                try:
                    replacement_uuid = UUID(str(replacement_id))
                except (TypeError, ValueError):
                    replacement_uuid = None
                replacement = (
                    await uow.session.scalar(
                        select(Conversation).where(
                            Conversation.tenant_id == LAB_TENANT_ID,
                            Conversation.id == replacement_uuid,
                            Conversation.owner_user_id == self._user_id(replacement_uuid),
                            Conversation.provider.in_((LAB_PROVIDER, "whatsapp")),
                            Conversation.channel.in_((Channel.APP, Channel.WHATSAPP)),
                            Conversation.status.in_(("active", "reset")),
                        )
                    )
                    if replacement_uuid is not None
                    else None
                )
                if replacement is not None:
                    replacement_metadata = dict(replacement.metadata_json or {})
                    return {
                        "session_id": str(replacement.id),
                        "mode": replacement_metadata.get("agent_lab_mode", "mock"),
                        "transport": replacement_metadata.get("agent_lab_transport", "playground"),
                        "mock_sender": replacement_metadata.get("mock_sender"),
                        "live_available": self.live_available(),
                        "synthetic": True,
                    }
            mode = str(metadata.get("agent_lab_mode") or "mock")
            transport = str(metadata.get("agent_lab_transport") or "playground")
            mock_sender = metadata.get("mock_sender")
            self._validate_session_config(mode, transport, mock_sender)
            is_whatsapp = (
                conversation.provider == "whatsapp" and conversation.channel is Channel.WHATSAPP
            )
            identity = None
            if is_whatsapp:
                if conversation.channel_identity_id is None:
                    raise TenantScopeError("WhatsApp session has no channel identity")
                try:
                    sender = phone_number(
                        str(conversation.external_thread_id or metadata.get("mock_sender") or "")
                    )
                except ValueError as exc:
                    raise TenantScopeError("WhatsApp session has an invalid sender") from exc
                identities = await phone_identities(uow.session, LAB_TENANT_ID, sender)
                if len(identities) != 1 or identities[0].id != conversation.channel_identity_id:
                    raise TenantScopeError("WhatsApp session identity binding changed")
                identity = await uow.session.scalar(
                    select(ChannelIdentity)
                    .where(
                        ChannelIdentity.tenant_id == LAB_TENANT_ID,
                        ChannelIdentity.id == conversation.channel_identity_id,
                    )
                    .with_for_update()
                )
                if identity is None or identity.user_id != user_id:
                    raise TenantScopeError("WhatsApp session identity is not owner-bound")
                identity_metadata = identity.metadata_json or {}
                if identity_metadata.get("synthetic") is not True or identity_metadata.get(
                    "agent_lab_session_id"
                ) != str(session_id):
                    raise TenantScopeError(
                        "WhatsApp identity is not a synthetic Agent Lab identity"
                    )
            replacement_uuid = await self._create_session_in_uow(
                uow,
                mode,
                transport,
                mock_sender,
                provider=conversation.provider if is_whatsapp else LAB_PROVIDER,
                channel=conversation.channel if is_whatsapp else Channel.APP,
                external_thread_id=conversation.external_thread_id if is_whatsapp else None,
                channel_identity_id=conversation.channel_identity_id if is_whatsapp else None,
                conversation_metadata={"agent_lab_whatsapp": True} if is_whatsapp else None,
            )
            if identity is not None:
                # Agent Lab reset creates a fresh synthetic user/session; keep the
                # synthetic phone bound to that replacement, never a real account.
                identity.user_id = self._user_id(replacement_uuid)
                identity.metadata_json = {
                    **identity.metadata_json,
                    "agent_lab_session_id": str(replacement_uuid),
                }
            conversation.status = "reset"
            conversation.metadata_json = {
                **metadata,
                "reset": True,
                "reset_at": datetime.now(UTC).isoformat(),
                "reset_session_id": str(replacement_uuid),
            }
            return {
                "session_id": str(replacement_uuid),
                "mode": mode,
                "transport": transport,
                "mock_sender": mock_sender,
                "live_available": self.live_available(),
                "synthetic": True,
            }

    async def send_message(
        self,
        session_id: UUID,
        text: str,
        *,
        external_message_id: str | None = None,
        evaluation_inline: bool = False,
        timestamp: datetime | None = None,
        metadata: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        conversation, user_id, mode = await self._session(session_id)
        if conversation.provider == "whatsapp":
            raise ValueError("WhatsApp sessions require the signed webhook ingress")
        if mode == "live" and not self.live_available():
            raise ValueError("live mode is unavailable until a model router is configured")
        if mode == "live":
            await self._enforce_live_budget()
        request_id = uuid4()
        external_message_id = external_message_id or str(request_id)
        thread_id = self._thread_id(session_id)
        envelope_metadata = {
            "conversation_id": str(session_id),
            "agent_lab_session_id": str(session_id),
            "agent_lab_mode": mode,
            "evaluation_inline": evaluation_inline,
            "request_id": str(request_id),
            "thread_id": thread_id,
            **(dict(metadata) if metadata else {}),
        }
        envelope = IncomingEnvelope(
            tenant_id=LAB_TENANT_ID,
            user_id=user_id,
            channel=Channel.APP,
            provider=LAB_PROVIDER,
            external_message_id=external_message_id,
            external_thread_id=thread_id,
            sender=str(user_id),
            recipients=[],
            text=text,
            timestamp=(timestamp or datetime.now(UTC)).astimezone(UTC),
            metadata=envelope_metadata,
        )
        result = await self.runtime.process_message(envelope, thread_id)
        worker_trigger = (
            {"status": "inline_evaluation"} if evaluation_inline else await self._trigger_worker()
        )
        return {
            **_json_safe(result),
            "status_url": f"/v1/admin/lab/jobs/{result['work_id']}?session_id={session_id}",
            "session_id": str(session_id),
            "worker_trigger": worker_trigger,
        }

    async def send_mock_webhook(
        self,
        session_id: UUID,
        *,
        sender: str,
        text: str,
        message_id: str,
        timestamp: datetime,
    ) -> dict[str, Any]:
        conversation, _user_id, mode = await self._session(session_id)
        metadata = conversation.metadata_json or {}
        if metadata.get("agent_lab_transport") != "mock-webhook":
            raise ValueError("session is not a mock-webhook session")
        if metadata.get("mock_sender") != sender:
            raise ValueError("mock sender does not match the synthetic session")
        if mode != "mock":
            raise ValueError("mock-webhook sessions must use mock mode")
        return await self.send_message(
            session_id,
            text,
            external_message_id=message_id,
            evaluation_inline=True,
            timestamp=timestamp,
            metadata={
                "agent_lab_transport": "mock-webhook",
                "mock_webhook": True,
                "mock_sender": sender,
            },
        )

    async def record_luna_consumer_review(
        self, session_id: UUID, review: Mapping[str, Any]
    ) -> dict[str, Any]:
        """Persist one authenticated, review-only Luna result for this itinerary."""

        from .consumer_review import (
            CONSUMER_REVIEW_MODEL,
            CONSUMER_REVIEW_SOURCE,
            build_consumer_review,
            itinerary_fingerprint,
            review_payload_digest,
        )

        await self._session(session_id)
        idempotency_key = str(review.get("idempotency_key") or "")
        if not idempotency_key:
            raise ValueError("consumer review idempotency_key is required")
        if str(review.get("model") or "") != CONSUMER_REVIEW_MODEL:
            raise ValueError(f"consumer review model must be {CONSUMER_REVIEW_MODEL}")
        review_status = str(review.get("status") or "")
        if review_status not in {"ready", "blocked", "unavailable"}:
            raise ValueError("consumer review status is invalid")
        suggestions = review.get("suggestions")
        if not isinstance(suggestions, list):
            raise ValueError("consumer review suggestions must be a list")
        if review_status == "ready" and not suggestions:
            raise ValueError("a ready Luna review requires at least one suggestion")
        if review_status != "ready" and suggestions:
            raise ValueError("blocked or unavailable Luna reviews cannot include suggestions")
        reason = str(review.get("reason") or "") or None
        if review_status != "ready" and not reason:
            raise ValueError("blocked or unavailable Luna reviews require a reason")
        summary = str(review.get("summary") or "")
        if not summary:
            raise ValueError("consumer review summary is required")

        async with self._uow() as uow:
            lab_tenant = await uow.session.scalar(
                select(Tenant).where(Tenant.id == LAB_TENANT_ID).with_for_update()
            )
            if lab_tenant is None:
                raise NotFoundError("agent lab tenant not found")
            conversation = await uow.session.scalar(
                select(Conversation)
                .where(
                    Conversation.tenant_id == LAB_TENANT_ID,
                    Conversation.id == session_id,
                    Conversation.owner_user_id == self._user_id(session_id),
                    Conversation.provider.in_((LAB_PROVIDER, "whatsapp")),
                    Conversation.channel.in_((Channel.APP, Channel.WHATSAPP)),
                    Conversation.status == "active",
                )
                .with_for_update()
            )
            if conversation is None or conversation.metadata_json.get("agent_lab") is not True:
                raise NotFoundError("agent lab session not found")
            view = await self.view(session_id)
            fingerprint = itinerary_fingerprint(view)
            if str(review.get("itinerary_fingerprint") or "") != fingerprint:
                raise ValueError(
                    "consumer review itinerary fingerprint does not match the current itinerary"
                )
            normalized_review = {
                "itinerary_fingerprint": fingerprint,
                "model": CONSUMER_REVIEW_MODEL,
                "status": review_status,
                "summary": summary,
                "suggestions": _json_safe(suggestions),
                "reason": reason,
            }
            payload_digest = review_payload_digest(normalized_review)
            metadata = dict(conversation.metadata_json or {})
            history = metadata.get("luna_consumer_reviews")
            history = (
                [item for item in history if isinstance(item, Mapping)]
                if isinstance(history, list)
                else []
            )
            tenant_metadata = dict(lab_tenant.metadata_json or {})
            global_records = tenant_metadata.get("luna_consumer_review_idempotency")
            global_records = (
                {
                    str(key): value
                    for key, value in global_records.items()
                    if isinstance(value, Mapping)
                }
                if isinstance(global_records, Mapping)
                else {}
            )
            previous = global_records.get(idempotency_key) or next(
                (item for item in history if item.get("idempotency_key") == idempotency_key),
                None,
            )
            if previous is not None:
                if previous.get("itinerary_fingerprint") != fingerprint:
                    raise ValueError("idempotency_key was already used for another itinerary")
                if (
                    previous.get("payload_digest", review_payload_digest(previous))
                    != payload_digest
                ):
                    raise ValueError(
                        "idempotency_key was already used for a different review payload"
                    )
                recorded = dict(previous)
                outcome = "replayed"
                if not any(item.get("idempotency_key") == idempotency_key for item in history):
                    history = [*history, recorded]
                metadata["luna_consumer_reviews"] = history
                metadata["luna_consumer_review"] = recorded
                global_records[idempotency_key] = recorded
                tenant_metadata["luna_consumer_review_idempotency"] = global_records
                lab_tenant.metadata_json = tenant_metadata
                conversation.metadata_json = metadata
            else:
                recorded = {
                    "schema": "vayca-luna-consumer-review.v1",
                    "status": review_status,
                    "source": CONSUMER_REVIEW_SOURCE,
                    "model": CONSUMER_REVIEW_MODEL,
                    "review_only": True,
                    "idempotency_key": idempotency_key,
                    "itinerary_fingerprint": fingerprint,
                    "payload_digest": payload_digest,
                    "summary": summary,
                    "suggestions": normalized_review["suggestions"],
                    "reason": reason,
                    "recorded_at": datetime.now(UTC).isoformat(),
                }
                # ponytail: one locked tenant metadata map keeps fresh-session retries durable;
                # use a unique table if review volume grows beyond operator scale.
                metadata["luna_consumer_reviews"] = [*history, recorded]
                metadata["luna_consumer_review"] = recorded
                global_records[idempotency_key] = recorded
                tenant_metadata["luna_consumer_review_idempotency"] = global_records
                lab_tenant.metadata_json = tenant_metadata
                conversation.metadata_json = metadata
                outcome = "recorded"
        return {
            "status": outcome,
            "session_id": str(session_id),
            "idempotency_key": idempotency_key,
            "consumer_review": build_consumer_review(view, recorded),
        }

    async def job(self, session_id: UUID, work_id: UUID) -> dict[str, Any]:
        _conversation, user_id, _mode = await self._session(session_id)
        result = await self.runtime.get_message_job(LAB_TENANT_ID, user_id, work_id)
        return {**_json_safe(result), "session_id": str(session_id)}

    async def approve(
        self, session_id: UUID, approval_id: UUID, *, approved: bool, response: str
    ) -> dict[str, Any]:
        _conversation, user_id, _mode = await self._session(session_id)
        async with self._uow() as uow:
            approval = await uow.session.scalar(
                select(Approval)
                .join(
                    Trip,
                    (Trip.id == Approval.trip_id) & (Trip.tenant_id == Approval.tenant_id),
                )
                .where(
                    Approval.tenant_id == LAB_TENANT_ID,
                    Approval.id == approval_id,
                    Approval.requested_by_user_id == user_id,
                    Trip.owner_user_id == user_id,
                )
            )
            if approval is None:
                raise NotFoundError("agent lab approval not found")
            if _value(approval.status) != ApprovalStatus.PENDING.value:
                raise ValueError("approval has already been resolved")
        result = await self.runtime.resume_approval(
            LAB_TENANT_ID,
            user_id,
            approval_id,
            Command(resume={"approved": approved, "response": response[:10_000]}),
        )
        result = _json_safe(result)
        work_id = result.get("work_id") if isinstance(result, Mapping) else None
        if work_id:
            result["status_url"] = f"/v1/admin/lab/jobs/{work_id}?session_id={session_id}"
            result["worker_trigger"] = await self._trigger_worker()
        result["session_id"] = str(session_id)
        return result

    async def feedback(
        self,
        session_id: UUID,
        *,
        run_id: UUID,
        helpful: bool,
        correction: str | None,
    ) -> dict[str, Any]:
        conversation, user_id, _mode = await self._session(session_id)
        async with self._uow() as uow:
            run = await uow.session.scalar(
                select(AgentRun).where(
                    AgentRun.tenant_id == LAB_TENANT_ID,
                    AgentRun.user_id == user_id,
                    AgentRun.conversation_id == conversation.id,
                    AgentRun.id == run_id,
                )
            )
            if run is None:
                raise NotFoundError("agent lab run not found")
        store = getattr(self.coordinator, "experience_store", None)
        if store is None:
            raise RuntimeError("experience storage is not configured")
        await store.record_feedback(
            tenant_id=LAB_TENANT_ID,
            user_id=user_id,
            run_id=run_id,
            feedback_type="agent_lab",
            dimension="overall",
            sentiment="positive" if helpful else "negative",
            text=correction,
            payload={"session_id": str(session_id), "helpful": helpful, "reviewed": False},
        )
        candidate_id = None
        if not helpful:
            async with self._uow() as uow:
                candidate = ImprovementCandidate(
                    tenant_id=LAB_TENANT_ID,
                    created_by_user_id=user_id,
                    case_id=f"feedback.{run_id}",
                    candidate_type="regression_case",
                    title="Review reported traveler response",
                    status="draft",
                    patch_json={"source_session_id": str(session_id), "source_run_id": str(run_id)},
                    evaluation_json={
                        "status": "unverified",
                        "expected_behavior_review_required": True,
                    },
                )
                uow.session.add(candidate)
                await uow.session.flush()
                candidate_id = str(candidate.id)
        return {
            "recorded": True,
            "session_id": str(session_id),
            "run_id": str(run_id),
            "candidate_id": candidate_id,
        }

    @staticmethod
    def _question_key(text: str) -> str | None:
        lowered = text.casefold()
        if "where are you going" in lowered or "city or region" in lowered:
            return "destination"
        if "start and end dates" in lowered or "exact dates" in lowered:
            return "dates"
        return None

    @classmethod
    def _transcript_message(cls, row: Message) -> dict[str, Any]:
        metadata = row.metadata_json or {}
        return {
            "id": str(row.id),
            "role": "assistant" if row.direction == "outbound" else "user",
            "text": row.text,
            "at": row.occurred_at.isoformat(),
            "question_key": cls._question_key(row.text) if row.direction == "outbound" else None,
            "run_id": metadata.get("agent_run_id"),
            "transport": metadata.get("agent_lab_transport"),
            "sender": metadata.get("mock_sender"),
        }

    async def view(self, session_id: UUID) -> dict[str, Any]:
        conversation, user_id, mode = await self._session(session_id)
        async with self._uow() as uow:
            messages = list(
                (
                    await uow.session.scalars(
                        select(Message)
                        .where(
                            Message.tenant_id == LAB_TENANT_ID,
                            Message.conversation_id == conversation.id,
                            Message.provider.in_((LAB_PROVIDER, "whatsapp")),
                        )
                        .order_by(Message.occurred_at, Message.created_at, Message.id)
                    )
                ).all()
            )
            deliveries = list(
                (
                    await uow.session.scalars(
                        select(OutboundDelivery).where(
                            OutboundDelivery.tenant_id == LAB_TENANT_ID,
                            OutboundDelivery.user_id == user_id,
                            OutboundDelivery.provider.in_((LAB_PROVIDER, "whatsapp")),
                        )
                    )
                ).all()
            )
            work_rows = list(
                (
                    await uow.session.scalars(
                        select(InboundWork).where(
                            InboundWork.tenant_id == LAB_TENANT_ID,
                            InboundWork.user_id == user_id,
                            InboundWork.provider.in_(
                                (LAB_PROVIDER, "whatsapp", "private-approval")
                            ),
                        )
                    )
                ).all()
            )
            work_rows = [
                row
                for row in work_rows
                if row.envelope.get("metadata", {}).get("agent_lab_session_id") == str(session_id)
                or row.thread_id == conversation.external_thread_id
            ]
            runs = list(
                (
                    await uow.session.scalars(
                        select(AgentRun)
                        .where(
                            AgentRun.tenant_id == LAB_TENANT_ID,
                            AgentRun.user_id == user_id,
                            AgentRun.conversation_id == conversation.id,
                        )
                        .order_by(AgentRun.created_at, AgentRun.id)
                    )
                ).all()
            )
            run_ids = [run.id for run in runs]
            steps = (
                list(
                    await uow.session.scalars(
                        select(AgentStep)
                        .where(
                            AgentStep.tenant_id == LAB_TENANT_ID,
                            AgentStep.run_id.in_(run_ids),
                        )
                        .order_by(AgentStep.sequence)
                    )
                )
                if run_ids
                else []
            )
            calls = (
                list(
                    (
                        await uow.session.scalars(
                            select(ModelCall).where(
                                ModelCall.tenant_id == LAB_TENANT_ID,
                                ModelCall.run_id.in_(run_ids),
                            )
                        )
                    ).all()
                )
                if run_ids
                else []
            )
            unknown_cost_runs = {
                call.run_id
                for call in calls
                if (call.metadata_json or {}).get("provider_metadata", {}).get("cost_status")
                == "unknown"
            }
            feedback = (
                list(
                    (
                        await uow.session.scalars(
                            select(UserFeedback).where(
                                UserFeedback.tenant_id == LAB_TENANT_ID,
                                UserFeedback.run_id.in_(run_ids),
                            )
                        )
                    ).all()
                )
                if run_ids
                else []
            )
            approvals = list(
                (
                    await uow.session.scalars(
                        select(Approval)
                        .join(
                            Trip,
                            (Trip.id == Approval.trip_id) & (Trip.tenant_id == Approval.tenant_id),
                        )
                        .where(
                            Approval.tenant_id == LAB_TENANT_ID,
                            Approval.requested_by_user_id == user_id,
                            Trip.owner_user_id == user_id,
                        )
                    )
                ).all()
            )
            action_ids = [approval.proposed_action_id for approval in approvals]
            actions = (
                list(
                    (
                        await uow.session.scalars(
                            select(ProposedAction).where(
                                ProposedAction.tenant_id == LAB_TENANT_ID,
                                ProposedAction.id.in_(action_ids),
                            )
                        )
                    ).all()
                )
                if action_ids
                else []
            )
            action_by_id = {action.id: action for action in actions}
            executions = (
                list(
                    (
                        await uow.session.scalars(
                            select(ExecutionRecord).where(
                                ExecutionRecord.tenant_id == LAB_TENANT_ID,
                                ExecutionRecord.proposed_action_id.in_(action_ids),
                            )
                        )
                    ).all()
                )
                if action_ids
                else []
            )
            active_trip_id = conversation.metadata_json.get("active_trip_id")
            trips = list(
                await uow.session.scalars(
                    select(Trip)
                    .where(Trip.tenant_id == LAB_TENANT_ID, Trip.owner_user_id == user_id)
                    .order_by(Trip.starts_on, Trip.id)
                )
            )
            trip = (
                await uow.session.scalar(
                    select(Trip).where(
                        Trip.tenant_id == LAB_TENANT_ID,
                        Trip.id == active_trip_id,
                        Trip.owner_user_id == user_id,
                    )
                )
                if active_trip_id
                else None
            )
            conversation_metadata = dict(conversation.metadata_json or {})
            planning_state = conversation_metadata.get("itinerary_question")
            drafts = conversation_metadata.get("itinerary_drafts")
            draft = drafts.get(str(active_trip_id)) if isinstance(drafts, Mapping) else None

        transcript = [self._transcript_message(row) for row in messages]
        transcript.extend(
            {
                "id": str(row.id),
                "role": "assistant",
                "text": row.message.get("text", ""),
                "at": row.created_at.isoformat(),
                "question_key": self._question_key(row.message.get("text", "")),
                "run_id": row.message.get("metadata", {}).get("agent_run_id"),
                "delivery_status": row.status,
            }
            for row in deliveries
        )
        transcript.sort(key=lambda item: (item["at"], item["id"]))
        from .consumer_review import build_consumer_review

        pending = conversation_metadata.get("pending_trip_creation")
        pending_flow = None
        if isinstance(pending, Mapping):
            pending_flow = {
                "type": "trip_creation",
                "question": pending.get("awaiting"),
            }
        elif isinstance(planning_state, Mapping):
            from .sightseeing import question_for

            question = question_for(
                planning_state.get("answers", {}), planning_state.get("destination", "")
            )
            pending_flow = {
                "type": "itinerary_questionnaire",
                "question": question.get("key") if question else "confirmation",
                "trip_id": planning_state.get("trip_id"),
            }
        itinerary = draft.get("itinerary") if isinstance(draft, Mapping) else None
        itinerary_revision = None
        itinerary_draft_id = None
        itinerary_version = None
        if isinstance(draft, Mapping):
            itinerary_revision = draft.get("updated_at")
            itinerary_draft_id = draft.get("draft_id") or draft.get("id")
            itinerary_version = draft.get("version")
        preferences = (
            itinerary.get("preferences")
            if isinstance(itinerary, Mapping)
            else conversation_metadata.get("sightseeing_preferences", {}).get(str(active_trip_id))
        )
        final_state = {
            "trip_created": trip is not None,
            "pending_question": (
                pending.get("awaiting")
                if isinstance(pending, Mapping)
                else pending_flow.get("question")
                if pending_flow
                else None
            ),
            "pending_flow": pending_flow,
            "active_trip_id": str(trip.id) if trip is not None else None,
            "destination": trip.destination if trip is not None else None,
            "starts_on": str(trip.starts_on) if trip is not None else None,
            "ends_on": str(trip.ends_on) if trip is not None else None,
            "itinerary_revision": itinerary_revision,
            "itinerary_draft_id": itinerary_draft_id,
            "itinerary_version": itinerary_version,
            "trip_count": len(trips),
            "trip_destinations": [item.destination for item in trips],
            "preferences": preferences or {},
            "itinerary": itinerary,
        }
        return {
            "session_id": str(session_id),
            "mode": mode,
            "transport": conversation_metadata.get("agent_lab_transport", "playground"),
            "mock_sender": conversation_metadata.get("mock_sender"),
            "live_available": self.live_available(),
            "daily_model_budget": await self.daily_model_budget(),
            "synthetic": True,
            "transcript": transcript,
            "jobs": [
                {
                    "work_id": str(row.id),
                    "status": row.status,
                    "stage": row.stage,
                    "attempts": row.attempts,
                    "error_code": row.error_code,
                    "approval_ids": row.result.get("approval_ids", []),
                }
                for row in work_rows
            ],
            "deliveries": [
                {
                    "delivery_id": str(row.id),
                    "status": row.status,
                    "attempts": row.attempts,
                    "dedupe_key": row.dedupe_key,
                    "external_message_id": row.external_message_id,
                    "last_error_code": row.last_error_code,
                    "created_at": row.created_at.isoformat(),
                }
                for row in deliveries
            ],
            "approvals": [
                {
                    "id": str(row.id),
                    "status": _value(row.status),
                    "title": action_by_id[row.proposed_action_id].title
                    if row.proposed_action_id in action_by_id
                    else None,
                    "description": action_by_id[row.proposed_action_id].description
                    if row.proposed_action_id in action_by_id
                    else None,
                    "action_type": _value(action_by_id[row.proposed_action_id].action_type)
                    if row.proposed_action_id in action_by_id
                    else None,
                }
                for row in approvals
            ],
            "approval_outcomes": {
                "pending": sum(_value(row.status) == "pending" for row in approvals),
                "decisions": [
                    {"approval_id": str(row.id), "status": _value(row.status)}
                    for row in approvals
                    if _value(row.status) != "pending"
                ],
                "executions": [
                    {"execution_id": str(row.id), "status": _value(row.status)}
                    for row in executions
                ],
            },
            "runs": [
                {
                    "run_id": str(run.id),
                    "status": run.status,
                    "task_type": run.task_type,
                    "initial_model": run.initial_model,
                    "final_model": run.final_model,
                    "initial_tier": run.initial_tier,
                    "final_tier": run.final_tier,
                    "tokens": {
                        "input": run.total_input_tokens,
                        "output": run.total_output_tokens,
                        "cached": run.total_cached_tokens,
                    },
                    "estimated_cost": None
                    if run.id in unknown_cost_runs
                    else str(run.estimated_cost),
                    "cost_status": "unavailable" if run.id in unknown_cost_runs else "estimated",
                    "latency_ms": run.latency_ms,
                    "model_calls": sum(call.run_id == run.id for call in calls),
                    "feedback_count": sum(item.run_id == run.id for item in feedback),
                    "prompt_version": run.prompt_version,
                    "policy_version": run.policy_version,
                    "router_version": run.router_version,
                    "routing_decision": run.routing_decision,
                    "steps": [
                        {
                            "sequence": step.sequence,
                            "kind": step.kind,
                            "tool_name": step.tool_name,
                            "outcome_type": step.outcome_type,
                        }
                        for step in steps
                        if step.run_id == run.id
                    ],
                }
                for run in runs
            ],
            "feedback": [
                {
                    "id": str(item.id),
                    "run_id": str(item.run_id),
                    "helpful": item.sentiment == "positive",
                    "correction": item.text,
                    "at": item.created_at.isoformat(),
                }
                for item in feedback
            ],
            "final_state": final_state,
            "consumer_review": build_consumer_review(
                {"final_state": final_state}, conversation_metadata.get("luna_consumer_review")
            ),
        }

    async def export_case(
        self,
        session_id: UUID,
        *,
        expected: Mapping[str, Any],
        reviewed: bool,
    ) -> dict[str, Any]:
        from evals.traveler_harness import safe_trace

        view = await self.view(session_id)
        conversation = [
            {"role": item["role"], "text": item["text"]}
            for item in view["transcript"]
            if item["role"] in {"user", "assistant"}
        ]
        source_run_id = view["runs"][-1]["run_id"] if view["runs"] else None
        corrections = [item["correction"] for item in view["feedback"] if item.get("correction")]
        result = {
            "case_id": f"agent-lab.{session_id}",
            "title": "Agent Lab reviewed conversation",
            "tags": ["agent-lab", view["mode"]],
            "conversation": conversation,
            "input_state": {"mode": view["mode"], "synthetic": True},
            "expected": dict(expected),
            "source_run_id": source_run_id,
            "severity": "review",
            "provenance": {
                "source": "agent_lab",
                "source_session_id": str(session_id),
                "reviewed": reviewed,
                "feedback_corrections": corrections,
                "provider_dependent": view["mode"] == "live",
            },
            "eval_version": "eval-v2-conversation",
        }
        return safe_trace(result)

    async def export_jsonl(
        self,
        session_id: UUID,
        *,
        expected: Mapping[str, Any],
        reviewed: bool,
    ) -> str:
        case = await self.export_case(session_id, expected=expected, reviewed=reviewed)
        return json.dumps(case, sort_keys=True, default=str) + "\n"
