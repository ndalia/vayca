"""Read-only operator cost reporting over the existing experience records."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import and_, select

from vayca_agent.db.models import (
    AgentRun,
    AgentStep,
    ModelCall,
    RecommendationRequestRecord,
)

ZERO = Decimal("0")


def _decimal(value: Any) -> Decimal:
    try:
        return Decimal(str(value or 0))
    except (ArithmeticError, TypeError, ValueError):
        return ZERO


def _money(value: Decimal) -> str:
    return format(value.quantize(Decimal("0.00000001")), "f")


def _timestamp(value: datetime | None) -> str | None:
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.astimezone(UTC).isoformat()


def _group(events: Iterable[Mapping[str, Any]], key: str) -> list[dict[str, Any]]:
    groups: dict[str, dict[str, Any]] = {}
    for event in events:
        label = str(event.get(key) or "Unknown")
        row = groups.setdefault(
            label,
            {
                "label": label,
                "cost_usd": ZERO,
                "events": 0,
                "calls": 0,
                "input_tokens": 0,
                "output_tokens": 0,
            },
        )
        row["cost_usd"] += _decimal(event.get("amount_usd"))
        row["events"] += 1
        row["calls"] += int(event.get("calls") or 0)
        row["input_tokens"] += int(event.get("input_tokens") or 0)
        row["output_tokens"] += int(event.get("output_tokens") or 0)
    return [
        {
            **row,
            "cost_usd": _money(row["cost_usd"]),
        }
        for row in sorted(groups.values(), key=lambda item: (-item["cost_usd"], item["label"]))
    ]


def aggregate_cost_events(events: list[Mapping[str, Any]], *, days: int) -> dict[str, Any]:
    """Aggregate already-normalized events without exposing prompts or outputs."""

    total = sum((_decimal(event.get("amount_usd")) for event in events), ZERO)
    model_cost = sum(
        (
            _decimal(event.get("amount_usd"))
            for event in events
            if event.get("source") == "model_call"
        ),
        ZERO,
    )
    external_cost = total - model_cost
    run_ids = {str(event["run_id"]) for event in events if event.get("run_id")}
    user_ids = {str(event["user_id"]) for event in events if event.get("user_id")}
    recent = sorted(events, key=lambda event: str(event.get("occurred_at") or ""), reverse=True)
    runs = _group(events, "run_id")[:20]
    for run in runs:
        run["task"] = next(
            (
                str(event.get("task"))
                for event in recent
                if str(event.get("run_id")) == run["label"]
            ),
            None,
        )
    unpriced_model_calls = sum(
        1
        for event in events
        if event.get("source") == "model_call" and not event.get("priced", False)
    )

    return {
        "window": {"days": days},
        "totals": {
            "known_cost_usd": _money(total),
            "model_cost_usd": _money(model_cost),
            "external_api_cost_usd": _money(external_cost),
            "events": len(events),
            "model_calls": sum(1 for event in events if event.get("source") == "model_call"),
            "provider_calls": sum(int(event.get("calls") or 0) for event in events),
            "runs": len(run_ids),
            "users": len(user_ids),
            "input_tokens": sum(int(event.get("input_tokens") or 0) for event in events),
            "output_tokens": sum(int(event.get("output_tokens") or 0) for event in events),
            "unpriced_model_calls": unpriced_model_calls,
        },
        "by_provider": _group(events, "provider"),
        "by_task": _group(events, "task"),
        "by_tool": _group(events, "tool"),
        "by_user": _group(events, "user_id"),
        "runs": runs,
        "events": [
            {
                "id": event.get("id"),
                "occurred_at": event.get("occurred_at"),
                "provider": event.get("provider"),
                "product": event.get("product"),
                "task": event.get("task"),
                "tool": event.get("tool"),
                "user_id": event.get("user_id"),
                "run_id": event.get("run_id"),
                "amount_usd": _money(_decimal(event.get("amount_usd"))),
                "source": event.get("source"),
                "status": event.get("status"),
            }
            for event in recent[:40]
        ],
        "coverage": {
            "measured": [
                "Model-call token estimates from model_calls",
                "Recommendation provider estimates from recommendation_requests",
            ],
            "not_connected": [
                "OpenAI account invoice, credits, and retries outside recorded calls",
                "Google Cloud Billing export and provider invoice totals",
                "Cloud Run, Cloud SQL, GCS, build, and other hosting charges",
                "Non-recommendation Google API calls without a durable usage record",
            ],
        },
    }


async def build_cost_report(session_factory: Any, *, days: int = 30) -> dict[str, Any]:
    """Build a bounded admin report from durable records already in the database."""

    since = datetime.now(UTC) - timedelta(days=days)
    async with session_factory() as session:
        model_rows = (
            await session.execute(
                select(ModelCall, AgentRun, AgentStep)
                .join(
                    AgentRun,
                    and_(
                        AgentRun.tenant_id == ModelCall.tenant_id,
                        AgentRun.id == ModelCall.run_id,
                    ),
                )
                .outerjoin(
                    AgentStep,
                    and_(
                        AgentStep.tenant_id == ModelCall.tenant_id,
                        AgentStep.id == ModelCall.step_id,
                    ),
                )
                .where(ModelCall.requested_at >= since)
                .order_by(ModelCall.requested_at.desc())
            )
        ).all()
        recommendation_rows = (
            await session.scalars(
                select(RecommendationRequestRecord)
                .where(RecommendationRequestRecord.created_at >= since)
                .order_by(RecommendationRequestRecord.created_at.desc())
            )
        ).all()

    events: list[dict[str, Any]] = []
    for call, run, step in model_rows:
        amount = _decimal(call.estimated_cost)
        events.append(
            {
                "id": str(call.id),
                "occurred_at": _timestamp(call.requested_at),
                "provider": call.provider,
                "product": call.model,
                "task": call.task_type,
                "tool": step.tool_name if step and step.tool_name else "model call",
                "user_id": str(run.user_id),
                "run_id": str(run.id),
                "amount_usd": amount,
                "source": "model_call",
                "calls": 1,
                "input_tokens": call.input_tokens,
                "output_tokens": call.output_tokens,
                "priced": amount > ZERO,
                "status": "success" if call.success else "failed",
            }
        )

    for row in recommendation_rows:
        provenance = row.data_provenance or {}
        amount = _decimal(provenance.get("provider_estimated_cost"))
        calls = int(provenance.get("provider_calls") or 0)
        if amount <= ZERO and calls <= 0:
            continue
        events.append(
            {
                "id": str(row.id),
                "occurred_at": _timestamp(row.created_at),
                "provider": "Google APIs",
                "product": "recommendation provider",
                "task": "recommendation",
                "tool": "recommendations",
                "user_id": str(row.user_id),
                "run_id": str(row.agent_run_id) if row.agent_run_id else None,
                "amount_usd": amount,
                "source": "recommendation_estimate",
                "calls": calls,
                "input_tokens": 0,
                "output_tokens": 0,
                "priced": amount > ZERO,
                "status": row.status,
            }
        )

    return aggregate_cost_events(events, days=days)


__all__ = ["aggregate_cost_events", "build_cost_report"]
