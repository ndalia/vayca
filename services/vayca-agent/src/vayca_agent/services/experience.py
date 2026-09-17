"""Canonical VAYCA experience storage and portable dataset projections."""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import func, select

from vayca_agent.db.models import AgentRun, AgentStep, ModelCall, UserFeedback

from .execution_trace import current_trace_id


def _json_safe(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_json_safe(item) for item in value]
    if isinstance(value, (UUID, datetime)):
        return str(value)
    if isinstance(value, Decimal):
        return str(value)
    if hasattr(value, "model_dump"):
        return _json_safe(value.model_dump(mode="json"))
    return value


@dataclass(frozen=True, slots=True)
class TrainingProvenance:
    """Eligibility is explicit; production records default to excluded."""

    training_eligible: bool = False
    training_exclusion_reason: str = "consent_not_recorded"
    contains_pii: bool = True
    redaction_status: str = "unredacted"
    consent_version: str | None = None
    data_provenance: Mapping[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        value = asdict(self)
        value["data_provenance"] = _json_safe(self.data_provenance or {})
        return value


class ExperienceStore:
    """Small persistence seam for runs, steps, model calls, and feedback."""

    def __init__(self, unit_of_work_factory: Callable[[], Any]) -> None:
        self._unit_of_work_factory = unit_of_work_factory

    async def start_run(
        self,
        *,
        tenant_id: UUID,
        user_id: UUID,
        conversation_id: UUID | None,
        root_message_id: UUID | None,
        task_type: str,
        input_state: Mapping[str, Any],
        complexity: Mapping[str, Any] | None = None,
        router_version: str = "router-v1",
        prompt_version: str = "prompt-v1",
        policy_version: str = "policy-v1",
    ) -> UUID:
        async with self._unit_of_work_factory() as uow:
            run = AgentRun(
                tenant_id=tenant_id,
                user_id=user_id,
                conversation_id=conversation_id,
                root_message_id=root_message_id,
                task_type=task_type,
                complexity_score=(complexity or {}).get("complexity_score"),
                routing_decision=_json_safe(complexity or {}),
                context_snapshot=_json_safe(input_state),
                prompt_version=prompt_version,
                policy_version=policy_version,
                router_version=router_version,
                data_provenance={
                    "source": "vayca_runtime",
                    "trace_id": current_trace_id(),
                    "created_at": datetime.now(UTC).isoformat(),
                },
            )
            uow.session.add(run)
            await uow.session.flush()
            uow.session.add(
                AgentStep(
                    tenant_id=tenant_id,
                    run_id=run.id,
                    sequence=0,
                    kind="input",
                    input_state=_json_safe(input_state),
                    output_state={},
                    data_provenance={"source": "inbound_message"},
                )
            )
            return run.id

    async def record_model_call(
        self,
        request: Any,
        response: Any,
        decision: Any,
        error: Exception | None,
    ) -> None:
        metadata = dict(getattr(request, "metadata", {}) or {})
        run_id = _uuid_or_none(metadata.get("run_id"))
        tenant_id = _uuid_or_none(metadata.get("tenant_id"))
        user_id = _uuid_or_none(metadata.get("user_id"))
        if run_id is None or tenant_id is None or user_id is None:
            return
        now = datetime.now(UTC)
        async with self._unit_of_work_factory() as uow:
            run = (
                await uow.session.execute(
                    select(AgentRun).where(
                        AgentRun.tenant_id == tenant_id,
                        AgentRun.id == run_id,
                        AgentRun.user_id == user_id,
                    )
                )
            ).scalar_one_or_none()
            if run is None:
                return
            max_sequence = await uow.session.scalar(
                select(func.max(AgentStep.sequence)).where(
                    AgentStep.tenant_id == tenant_id, AgentStep.run_id == run_id
                )
            )
            step = AgentStep(
                tenant_id=tenant_id,
                run_id=run_id,
                sequence=int(max_sequence or 0) + 1,
                kind="model_call",
                input_state={
                    "task_type": str(request.task_type),
                    "messages": _json_safe(request.messages),
                    "response_schema": getattr(request.response_schema, "__name__", None),
                    "tool_count": len(request.tool_definitions),
                },
                output_state={
                    "text": getattr(response, "text", ""),
                    "structured_output": _json_safe(getattr(response, "structured_output", None)),
                    "tool_calls": _json_safe(getattr(response, "tool_calls", [])),
                    "finish_reason": getattr(response, "finish_reason", None),
                    "error": getattr(response, "error", None) or (_error_text(error)),
                },
                tool_name=(
                    str(getattr(response, "tool_calls", [])[0].get("type"))
                    if getattr(response, "tool_calls", [])
                    and isinstance(getattr(response, "tool_calls", [])[0], Mapping)
                    else None
                ),
                outcome_type="model_response",
                data_provenance={
                    "provider": getattr(response, "provider", None),
                    "model": getattr(response, "model", None),
                    "router_version": "router-v1",
                    "prompt_version": metadata.get("prompt_version", "prompt-v1"),
                    "policy_version": metadata.get("policy_version", "policy-v1"),
                },
            )
            uow.session.add(step)
            await uow.session.flush()
            uow.session.add(
                ModelCall(
                    tenant_id=tenant_id,
                    run_id=run_id,
                    step_id=step.id,
                    provider=str(response.provider),
                    model=str(response.model),
                    model_tier=str(response.tier.value),
                    task_type=str(request.task_type),
                    reasoning_effort=request.reasoning_effort,
                    requested_at=now,
                    completed_at=now,
                    latency_ms=int(response.latency_ms),
                    input_tokens=int(response.input_tokens),
                    output_tokens=int(response.output_tokens),
                    cached_tokens=int(response.cached_tokens),
                    estimated_cost=Decimal(str(response.estimated_cost)),
                    success=error is None and not response.error,
                    retry_count=int(response.retry_count),
                    escalation_reason=(
                        response.escalation_reasons[-1] if response.escalation_reasons else None
                    ),
                    provider_request_id=response.provider_request_id,
                    error_code=response.error or _error_text(error),
                    metadata_json={
                        "routing": _json_safe(decision.as_dict()),
                        "trace_id": current_trace_id(),
                        "tool_calls": _json_safe(getattr(response, "tool_calls", [])),
                        "provider_metadata": _json_safe(getattr(response, "provider_metadata", {})),
                        "prompt_version": metadata.get("prompt_version", "prompt-v1"),
                        "policy_version": metadata.get("policy_version", "policy-v1"),
                    },
                )
            )
            if run.initial_model is None:
                run.initial_model = str(response.model)
                run.initial_tier = str(response.tier.value)
            run.final_model = str(response.model)
            run.final_tier = str(response.tier.value)
            run.routing_decision = _json_safe(decision.as_dict())
            run.total_input_tokens += int(response.input_tokens)
            run.total_output_tokens += int(response.output_tokens)
            run.total_cached_tokens += int(response.cached_tokens)
            run.estimated_cost += Decimal(str(response.estimated_cost))
            run.latency_ms += int(response.latency_ms)
            run.escalation_count = max(run.escalation_count, int(response.escalation_count))
            run.escalation_reasons = list(response.escalation_reasons)

    async def finish_run(
        self,
        tenant_id: UUID,
        user_id: UUID,
        run_id: UUID,
        *,
        status: str,
        response_text: str | None = None,
    ) -> None:
        async with self._unit_of_work_factory() as uow:
            run = (
                await uow.session.execute(
                    select(AgentRun).where(
                        AgentRun.tenant_id == tenant_id,
                        AgentRun.user_id == user_id,
                        AgentRun.id == run_id,
                    )
                )
            ).scalar_one_or_none()
            if run is None:
                return
            run.status = status
            run.final_response = {
                "text": response_text or "",
                "recorded_at": datetime.now(UTC).isoformat(),
            }

    async def record_feedback(
        self,
        *,
        tenant_id: UUID,
        user_id: UUID,
        run_id: UUID,
        feedback_type: str,
        dimension: str | None = None,
        sentiment: str | None = None,
        text: str | None = None,
        payload: Mapping[str, Any] | None = None,
    ) -> None:
        async with self._unit_of_work_factory() as uow:
            run = (
                await uow.session.execute(
                    select(AgentRun).where(
                        AgentRun.tenant_id == tenant_id,
                        AgentRun.user_id == user_id,
                        AgentRun.id == run_id,
                    )
                )
            ).scalar_one_or_none()
            if run is None:
                return
            uow.session.add(
                UserFeedback(
                    tenant_id=tenant_id,
                    run_id=run_id,
                    user_id=user_id,
                    feedback_type=feedback_type,
                    dimension=dimension,
                    sentiment=sentiment,
                    text=text,
                    payload=_json_safe(payload or {}),
                    data_provenance={"source": "user_message"},
                )
            )

    async def get_run(self, tenant_id: UUID, user_id: UUID, run_id: UUID) -> dict[str, Any] | None:
        async with self._unit_of_work_factory() as uow:
            run = (
                await uow.session.execute(
                    select(AgentRun).where(
                        AgentRun.tenant_id == tenant_id,
                        AgentRun.user_id == user_id,
                        AgentRun.id == run_id,
                    )
                )
            ).scalar_one_or_none()
            if run is None:
                return None
            steps = (
                (
                    await uow.session.execute(
                        select(AgentStep)
                        .where(AgentStep.tenant_id == tenant_id, AgentStep.run_id == run_id)
                        .order_by(AgentStep.sequence)
                    )
                )
                .scalars()
                .all()
            )
            calls = (
                (
                    await uow.session.execute(
                        select(ModelCall)
                        .where(ModelCall.tenant_id == tenant_id, ModelCall.run_id == run_id)
                        .order_by(ModelCall.created_at)
                    )
                )
                .scalars()
                .all()
            )
            feedback = (
                (
                    await uow.session.execute(
                        select(UserFeedback)
                        .where(UserFeedback.tenant_id == tenant_id, UserFeedback.run_id == run_id)
                        .order_by(UserFeedback.created_at)
                    )
                )
                .scalars()
                .all()
            )
            return {
                "run": _run_projection(run),
                "steps": [_step_projection(step) for step in steps],
                "model_calls": [_model_call_projection(call) for call in calls],
                "feedback": [_feedback_projection(item) for item in feedback],
            }

    async def metrics(self, tenant_id: UUID, user_id: UUID, limit: int = 1000) -> dict[str, Any]:
        async with self._unit_of_work_factory() as uow:
            rows = (
                (
                    await uow.session.execute(
                        select(ModelCall)
                        .join(
                            AgentRun,
                            (AgentRun.tenant_id == ModelCall.tenant_id)
                            & (AgentRun.id == ModelCall.run_id),
                        )
                        .where(ModelCall.tenant_id == tenant_id, AgentRun.user_id == user_id)
                        .order_by(ModelCall.created_at.desc())
                        .limit(limit)
                    )
                )
                .scalars()
                .all()
            )
            runs = list(
                await uow.session.scalars(
                    select(AgentRun)
                    .where(AgentRun.tenant_id == tenant_id, AgentRun.user_id == user_id)
                    .order_by(AgentRun.created_at.desc())
                    .limit(limit)
                )
            )
        if not rows:
            return {
                "runs": len(runs),
                "successful_runs": sum(row.status == "completed" for row in runs),
                "failed_runs": sum(row.status == "failed" for row in runs),
                "model_calls": 0,
                "success_rate": 0.0,
                "escalation_rate": 0.0,
            }
        successful = sum(row.success for row in rows)
        escalated_runs = sum(row.escalation_count > 0 for row in runs)
        total_cost = sum((row.estimated_cost for row in rows), Decimal("0"))
        successful_runs = sum(row.status == "completed" for row in runs)
        latencies = sorted(max(row.latency_ms, 0) for row in rows)
        tool_calls = sum(
            len(row.metadata_json.get("tool_calls", []))
            for row in rows
            if isinstance(row.metadata_json, Mapping)
        )
        return {
            "runs": len(runs),
            "successful_runs": successful_runs,
            "failed_runs": sum(row.status == "failed" for row in runs),
            "model_calls": len(rows),
            "success_rate": round(successful / len(rows), 4),
            "escalation_rate": round(escalated_runs / len(runs), 4) if runs else 0.0,
            "input_tokens": sum(row.input_tokens for row in rows),
            "output_tokens": sum(row.output_tokens for row in rows),
            "estimated_cost": str(total_cost),
            "average_cost_per_run": str(total_cost / len(runs)) if runs else "0",
            "cost_per_successful_run": str(total_cost / successful_runs)
            if successful_runs
            else "0",
            "latency_ms": {
                "p50": _percentile(latencies, 0.50),
                "p95": _percentile(latencies, 0.95),
            },
            "tool_calls": tool_calls,
            "tool_calls_per_run": round(tool_calls / len(runs), 4) if runs else 0.0,
            "by_model": _group_metrics(rows, "model"),
            "by_task": _group_metrics(rows, "task_type"),
            "by_tier": _group_metrics(rows, "model_tier"),
        }


def _uuid_or_none(value: Any) -> UUID | None:
    try:
        return UUID(str(value)) if value else None
    except (TypeError, ValueError, AttributeError):
        return None


def _error_text(error: Exception | None) -> str | None:
    return type(error).__name__.lower() if error else None


def _run_projection(row: AgentRun) -> dict[str, Any]:
    return {
        "id": str(row.id),
        "task_type": row.task_type,
        "prompt_version": row.prompt_version,
        "policy_version": row.policy_version,
        "router_version": row.router_version,
        "status": row.status,
        "initial_model": row.initial_model,
        "final_model": row.final_model,
        "initial_tier": row.initial_tier,
        "final_tier": row.final_tier,
        "routing_decision": row.routing_decision,
        "context_snapshot": row.context_snapshot,
        "final_response": row.final_response,
        "tokens": {
            "input": row.total_input_tokens,
            "output": row.total_output_tokens,
            "cached": row.total_cached_tokens,
        },
        "estimated_cost": str(row.estimated_cost),
        "latency_ms": row.latency_ms,
        "escalation_count": row.escalation_count,
        "escalation_reasons": row.escalation_reasons,
        "provenance": {
            "training_eligible": row.training_eligible,
            "training_exclusion_reason": row.training_exclusion_reason,
            "contains_pii": row.contains_pii,
            "redaction_status": row.redaction_status,
            "consent_version": row.consent_version,
            "data_provenance": row.data_provenance,
        },
    }


def _step_projection(row: AgentStep) -> dict[str, Any]:
    return {
        "id": str(row.id),
        "sequence": row.sequence,
        "kind": row.kind,
        "input_state": row.input_state,
        "output_state": row.output_state,
        "tool_name": row.tool_name,
        "outcome_type": row.outcome_type,
        "provenance": {
            "training_eligible": row.training_eligible,
            "contains_pii": row.contains_pii,
            "redaction_status": row.redaction_status,
            "data_provenance": row.data_provenance,
        },
    }


def _model_call_projection(row: ModelCall) -> dict[str, Any]:
    return {
        "id": str(row.id),
        "provider": row.provider,
        "model": row.model,
        "model_tier": row.model_tier,
        "task_type": row.task_type,
        "latency_ms": row.latency_ms,
        "input_tokens": row.input_tokens,
        "output_tokens": row.output_tokens,
        "cached_tokens": row.cached_tokens,
        "estimated_cost": str(row.estimated_cost),
        "success": row.success,
        "retry_count": row.retry_count,
        "escalation_reason": row.escalation_reason,
        "error_code": row.error_code,
        "metadata": row.metadata_json,
    }


def _feedback_projection(row: UserFeedback) -> dict[str, Any]:
    return {
        "id": str(row.id),
        "feedback_type": row.feedback_type,
        "dimension": row.dimension,
        "sentiment": row.sentiment,
        "text": row.text,
        "payload": row.payload,
    }


def _group_metrics(rows: list[ModelCall], key: str) -> dict[str, dict[str, Any]]:
    grouped: dict[str, list[ModelCall]] = {}
    for row in rows:
        grouped.setdefault(str(getattr(row, key)), []).append(row)
    return {
        name: {
            "calls": len(items),
            "success_rate": round(sum(item.success for item in items) / len(items), 4),
            "estimated_cost": str(sum((item.estimated_cost for item in items), Decimal("0"))),
        }
        for name, items in grouped.items()
    }


def _percentile(values: list[int], percentile: float) -> int:
    if not values:
        return 0
    index = min(len(values) - 1, round((len(values) - 1) * percentile))
    return values[index]


def sft_example(run: Mapping[str, Any]) -> dict[str, Any] | None:
    """Build a provider-neutral SFT row only after explicit redaction/consent."""

    provenance = run.get("provenance", {})
    if (
        not provenance.get("training_eligible")
        or provenance.get("redaction_status") != "redacted"
        or not provenance.get("consent_version")
    ):
        return None
    for step in run.get("steps", []):
        step_provenance = step.get("provenance", {}) if isinstance(step, Mapping) else {}
        if step_provenance and (
            not step_provenance.get("training_eligible")
            or step_provenance.get("redaction_status") != "redacted"
        ):
            return None
    return {
        "input_state": run.get("context_snapshot", {}),
        "available_tools": [],
        "target_actions": run.get("steps", []),
        "target_response": run.get("final_response", {}),
    }


def preference_example(
    run: Mapping[str, Any], *, chosen: Mapping[str, Any], rejected: Mapping[str, Any], reason: str
) -> dict[str, Any] | None:
    if sft_example(run) is None:
        return None
    return {
        "input_state": run.get("context_snapshot", {}),
        "chosen_trajectory": _json_safe(chosen),
        "rejected_trajectory": _json_safe(rejected),
        "preference_reason": reason,
        "evidence": run.get("feedback", []),
    }


def trajectory_example(run: Mapping[str, Any]) -> dict[str, Any] | None:
    if sft_example(run) is None:
        return None
    return {
        "state": run.get("context_snapshot", {}),
        "steps": run.get("steps", []),
        "outcome": run.get("final_response", {}),
    }


def jsonl(rows: list[Mapping[str, Any]]) -> str:
    """Portable local export; callers decide which redacted rows to include."""

    return "\n".join(json.dumps(_json_safe(row), sort_keys=True) for row in rows) + (
        "\n" if rows else ""
    )
