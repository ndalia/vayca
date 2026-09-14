"""Read-only operator cost reporting over the existing experience records."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import and_, or_, select

from vayca_agent.db.models import (
    AgentRun,
    AgentStep,
    ChannelIdentity,
    ModelCall,
    RecommendationRequestRecord,
    User,
)

ZERO = Decimal("0")
UNKNOWN_COST_STATUS = "unknown"
UNAVAILABLE_COST_STATUS = "unavailable"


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


def _user_key(tenant_id: UUID, user_id: UUID) -> str:
    return f"{tenant_id}:{user_id}"


def _enum_value(value: Any) -> str | None:
    return str(getattr(value, "value", value)) if value is not None else None


def _provider_cost_status(metadata: Any) -> str | None:
    """Read the provider estimate status without exposing provider payloads."""

    if not isinstance(metadata, Mapping):
        return None
    provider_metadata = metadata.get("provider_metadata")
    if not isinstance(provider_metadata, Mapping):
        return None
    status = provider_metadata.get("cost_status")
    return str(status) if status is not None else None


def _cost_unavailable(event: Mapping[str, Any]) -> bool:
    status = str(event.get("cost_status") or "").lower()
    return status in {UNKNOWN_COST_STATUS, UNAVAILABLE_COST_STATUS} or (
        event.get("source") == "model_call"
        and event.get("priced") is False
        and event.get("cost_status") is None
    )


def _explicit_cost_unavailable(event: Mapping[str, Any]) -> bool:
    return str(event.get("cost_status") or "").lower() == UNKNOWN_COST_STATUS


def _cost_row(row: Mapping[str, Any], unavailable: bool) -> dict[str, Any]:
    result = {
        **row,
        "cost_usd": None if unavailable else _money(row["cost_usd"]),
    }
    if unavailable:
        result["cost_status"] = UNAVAILABLE_COST_STATUS
    return result


def _profiles(rows: Sequence[tuple[User, ChannelIdentity | None]]) -> dict[str, dict[str, Any]]:
    profiles: dict[str, dict[str, Any]] = {}
    for user, identity in rows:
        key = _user_key(user.tenant_id, user.id)
        profile = profiles.setdefault(
            key,
            {
                "key": key,
                "tenant_id": str(user.tenant_id),
                "user_id": str(user.id),
                "display_name": user.display_name,
                "timezone": user.timezone,
                "home_airport": user.home_airport,
                "contact": None,
                "channel": None,
                "provider": None,
                "identities": [],
            },
        )
        if identity is None:
            continue
        identity_row = {
            "provider": identity.provider,
            "channel": _enum_value(identity.channel),
            "display_name": identity.display_name,
            "external_identity": identity.external_identity,
        }
        profile["identities"].append(identity_row)
        profile["contact"] = profile["contact"] or identity.external_identity
        profile["channel"] = profile["channel"] or identity_row["channel"]
        profile["provider"] = profile["provider"] or identity.provider
    return profiles


def _profile_for(profiles: Mapping[str, Mapping[str, Any]], key: str) -> Mapping[str, Any]:
    return profiles.get(key, {})


def _event_failed(event: Mapping[str, Any]) -> bool:
    return str(event.get("status") or "").lower() in {"failed", "error", "errored"}


def _event_successful(event: Mapping[str, Any]) -> bool:
    return str(event.get("status") or "").lower() in {
        "success",
        "succeeded",
        "complete",
        "completed",
    }


def _daily(events: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    groups: dict[str, dict[str, Any]] = {}
    unavailable: dict[str, bool] = {}
    for event in events:
        day = str(event.get("occurred_at") or "unknown")[:10]
        row = groups.setdefault(
            day,
            {
                "date": day,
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
        unavailable[day] = unavailable.get(day, False) or _explicit_cost_unavailable(event)
    return [
        _cost_row(row, unavailable.get(row["date"], False))
        for row in sorted(groups.values(), key=lambda item: item["date"], reverse=True)
    ]


def _observability(events: Iterable[Mapping[str, Any]]) -> dict[str, Any]:
    rows = list(events)
    failed = sum(1 for event in rows if _event_failed(event))
    successful = sum(1 for event in rows if _event_successful(event))
    terminal = successful + failed
    latency_values = [
        int(event.get("latency_ms") or 0) for event in rows if event.get("latency_ms") is not None
    ]
    return {
        "events": len(rows),
        "successful_events": successful,
        "failed_events": failed,
        "pending_events": len(rows) - terminal,
        "success_rate_pct": round((successful / terminal) * 100, 1) if terminal else None,
        "avg_latency_ms": round(sum(latency_values) / len(latency_values))
        if latency_values
        else None,
        "total_latency_ms": sum(latency_values),
        "retries": sum(int(event.get("retry_count") or 0) for event in rows),
        "escalations": sum(int(event.get("escalations") or 0) for event in rows),
    }


def _run_summaries(
    runs: Sequence[AgentRun],
    events: Sequence[Mapping[str, Any]],
    steps_by_run: Mapping[str, Sequence[AgentStep]],
    profiles: Mapping[str, Mapping[str, Any]],
) -> list[dict[str, Any]]:
    by_run: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for event in events:
        if event.get("run_id"):
            by_run[str(event["run_id"])].append(event)
    summaries: list[dict[str, Any]] = []
    for run in runs:
        run_id = str(run.id)
        run_events = by_run.get(run_id, [])
        profile = _profile_for(profiles, _user_key(run.tenant_id, run.user_id))
        activity = [str(event["occurred_at"]) for event in run_events if event.get("occurred_at")]
        activity.append(_timestamp(run.updated_at) or _timestamp(run.created_at) or "")
        cost = sum((_decimal(event.get("amount_usd")) for event in run_events), ZERO)
        cost_unavailable = any(_cost_unavailable(event) for event in run_events)
        latency = int(run.latency_ms or 0) or sum(
            int(event.get("latency_ms") or 0) for event in run_events
        )
        summaries.append(
            {
                "id": run_id,
                "tenant_id": str(run.tenant_id),
                "user_id": str(run.user_id),
                "user_name": profile.get("display_name"),
                "contact": profile.get("contact"),
                "task": run.task_type,
                "status": run.status,
                "created_at": _timestamp(run.created_at),
                "last_activity_at": max(activity) if activity else None,
                "cost_usd": None if cost_unavailable else _money(cost),
                "cost_status": UNAVAILABLE_COST_STATUS if cost_unavailable else "estimated",
                "events": len(run_events),
                "model_calls": sum(
                    1 for event in run_events if event.get("source") == "model_call"
                ),
                "provider_calls": sum(int(event.get("calls") or 0) for event in run_events),
                "input_tokens": sum(int(event.get("input_tokens") or 0) for event in run_events),
                "output_tokens": sum(int(event.get("output_tokens") or 0) for event in run_events),
                "cached_tokens": int(run.total_cached_tokens or 0),
                "latency_ms": latency,
                "failed_calls": sum(1 for event in run_events if _event_failed(event)),
                "retries": sum(int(event.get("retry_count") or 0) for event in run_events),
                "escalations": int(run.escalation_count or 0)
                + sum(int(event.get("escalations") or 0) for event in run_events),
                "steps": len(steps_by_run.get(run_id, [])),
                "models": sorted(
                    {str(event["product"]) for event in run_events if event.get("product")}
                ),
                "providers": sorted(
                    {str(event["provider"]) for event in run_events if event.get("provider")}
                ),
                "contains_pii": bool(run.contains_pii),
                "redaction_status": run.redaction_status,
                "trace_available": True,
            }
        )
    return sorted(
        summaries,
        key=lambda item: (_decimal(item["cost_usd"]), item.get("last_activity_at") or ""),
        reverse=True,
    )


def _user_summaries(
    events: Sequence[Mapping[str, Any]],
    runs: Sequence[Mapping[str, Any]],
    profiles: Mapping[str, Mapping[str, Any]],
) -> list[dict[str, Any]]:
    by_user: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for event in events:
        if event.get("user_key"):
            by_user[str(event["user_key"])].append(event)
    runs_by_user: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for run in runs:
        runs_by_user[f"{run['tenant_id']}:{run['user_id']}"].append(run)
    summaries: list[dict[str, Any]] = []
    for key in set(profiles) | set(by_user) | set(runs_by_user):
        profile = _profile_for(profiles, key)
        user_events = by_user.get(key, [])
        user_runs = runs_by_user.get(key, [])
        if not user_events and not user_runs:
            continue
        cost_unavailable = any(_cost_unavailable(event) for event in user_events) or any(
            run.get("cost_status") == UNAVAILABLE_COST_STATUS for run in user_runs
        )
        successful_runs = sum(
            1 for run in user_runs if str(run.get("status")) in {"completed", "success"}
        )
        latencies = [int(run.get("latency_ms") or 0) for run in user_runs if run.get("latency_ms")]
        last_seen = [str(event["occurred_at"]) for event in user_events if event.get("occurred_at")]
        last_seen.extend(
            str(run["last_activity_at"]) for run in user_runs if run.get("last_activity_at")
        )
        summaries.append(
            {
                "key": key,
                "tenant_id": profile.get("tenant_id") or key.split(":", 1)[0],
                "user_id": profile.get("user_id") or key.split(":", 1)[-1],
                "display_name": profile.get("display_name") or "Unknown user",
                "contact": profile.get("contact"),
                "channel": profile.get("channel"),
                "provider": profile.get("provider"),
                "events": len(user_events),
                "calls": sum(int(event.get("calls") or 0) for event in user_events),
                "runs": len(user_runs),
                "cost_usd": (
                    None
                    if cost_unavailable
                    else _money(
                        sum((_decimal(event.get("amount_usd")) for event in user_events), ZERO)
                    )
                ),
                "cost_status": UNAVAILABLE_COST_STATUS if cost_unavailable else "estimated",
                "input_tokens": sum(int(event.get("input_tokens") or 0) for event in user_events),
                "output_tokens": sum(int(event.get("output_tokens") or 0) for event in user_events),
                "failed_runs": sum(
                    1 for run in user_runs if str(run.get("status")) in {"failed", "error"}
                ),
                "success_rate_pct": round((successful_runs / len(user_runs)) * 100, 1)
                if user_runs
                else None,
                "avg_latency_ms": round(sum(latencies) / len(latencies)) if latencies else None,
                "retries": sum(int(run.get("retries") or 0) for run in user_runs),
                "escalations": sum(int(run.get("escalations") or 0) for run in user_runs),
                "last_seen": max(last_seen) if last_seen else None,
            }
        )
    return sorted(
        summaries,
        key=lambda item: (_decimal(item["cost_usd"]), item["display_name"]),
        reverse=True,
    )


def _group(events: Iterable[Mapping[str, Any]], key: str) -> list[dict[str, Any]]:
    groups: dict[str, dict[str, Any]] = {}
    unavailable: dict[str, bool] = {}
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
        unavailable[label] = unavailable.get(label, False) or _explicit_cost_unavailable(event)
    return [
        _cost_row(row, unavailable.get(row["label"], False))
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
        if event.get("source") == "model_call"
        and (
            str(event.get("cost_status") or "").lower() == UNKNOWN_COST_STATUS
            or not event.get("priced", False)
        )
    )
    cost_unavailable = any(_explicit_cost_unavailable(event) for event in events)
    totals = {
        "known_cost_usd": None if cost_unavailable else _money(total),
        "model_cost_usd": None if cost_unavailable else _money(model_cost),
        "external_api_cost_usd": _money(external_cost),
        "events": len(events),
        "model_calls": sum(1 for event in events if event.get("source") == "model_call"),
        "provider_calls": sum(int(event.get("calls") or 0) for event in events),
        "runs": len(run_ids),
        "users": len(user_ids),
        "input_tokens": sum(int(event.get("input_tokens") or 0) for event in events),
        "output_tokens": sum(int(event.get("output_tokens") or 0) for event in events),
        "unpriced_model_calls": unpriced_model_calls,
    }
    if cost_unavailable:
        totals["cost_status"] = UNAVAILABLE_COST_STATUS

    return {
        "generated_at": datetime.now(UTC).isoformat(),
        "window": {"days": days},
        "totals": totals,
        "by_provider": _group(events, "provider"),
        "by_task": _group(events, "task"),
        "by_tool": _group(events, "tool"),
        "by_user": _group(events, "user_id"),
        "daily": _daily(events),
        "observability": _observability(events),
        "runs": runs,
        "events": [
            {
                "id": event.get("id"),
                "occurred_at": event.get("occurred_at"),
                "provider": event.get("provider"),
                "product": event.get("product"),
                "task": event.get("task"),
                "tool": event.get("tool"),
                "user_name": event.get("user_name"),
                "contact": event.get("contact"),
                "user_id": event.get("user_id"),
                "run_id": event.get("run_id"),
                "step_id": event.get("step_id"),
                "amount_usd": (
                    None if _cost_unavailable(event) else _money(_decimal(event.get("amount_usd")))
                ),
                "cost_status": (
                    UNAVAILABLE_COST_STATUS
                    if _cost_unavailable(event)
                    else event.get("cost_status")
                ),
                "source": event.get("source"),
                "status": event.get("status"),
                "latency_ms": event.get("latency_ms"),
                "retry_count": event.get("retry_count", 0),
                "request_id": event.get("request_id"),
                "error_code": event.get("error_code"),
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


async def build_cost_report(
    session_factory: Any,
    *,
    days: int = 30,
    user_id: UUID | None = None,
    provider: str | None = None,
    task: str | None = None,
    status: str | None = None,
) -> dict[str, Any]:
    """Build an authenticated, metadata-only report from durable records."""

    since = datetime.now(UTC) - timedelta(days=days)
    async with session_factory() as session:
        run_conditions = [AgentRun.created_at >= since]
        if user_id is not None:
            run_conditions.append(AgentRun.user_id == user_id)
        if task:
            run_conditions.append(AgentRun.task_type == task)
        if status:
            run_conditions.append(AgentRun.status == status)
        run_rows = (
            await session.scalars(
                select(AgentRun).where(*run_conditions).order_by(AgentRun.created_at.desc())
            )
        ).all()

        model_conditions = [ModelCall.requested_at >= since]
        if user_id is not None:
            model_conditions.append(AgentRun.user_id == user_id)
        if task:
            model_conditions.append(ModelCall.task_type == task)
        if provider:
            model_conditions.append(ModelCall.provider == provider)
        if status:
            model_conditions.append(AgentRun.status == status)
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
                .where(*model_conditions)
                .order_by(ModelCall.requested_at.desc())
            )
        ).all()

        recommendation_conditions = [RecommendationRequestRecord.created_at >= since]
        if user_id is not None:
            recommendation_conditions.append(RecommendationRequestRecord.user_id == user_id)
        if status:
            recommendation_conditions.append(RecommendationRequestRecord.status == status)
        recommendation_rows = (
            await session.scalars(
                select(RecommendationRequestRecord)
                .where(*recommendation_conditions)
                .order_by(RecommendationRequestRecord.created_at.desc())
            )
        ).all()

        run_map = {str(run.id): run for run in run_rows}
        for _, run, _ in model_rows:
            run_map.setdefault(str(run.id), run)
        run_rows = list(run_map.values())
        run_ids = [run.id for run in run_rows]
        steps = (
            (
                await session.scalars(
                    select(AgentStep)
                    .where(AgentStep.run_id.in_(run_ids))
                    .order_by(AgentStep.run_id, AgentStep.sequence)
                )
            ).all()
            if run_ids
            else []
        )
        profile_pairs = {(run.tenant_id, run.user_id) for run in run_rows}
        profile_pairs.update((row.tenant_id, row.user_id) for row in recommendation_rows)
        profile_clause = (
            or_(*[and_(User.tenant_id == tenant, User.id == uid) for tenant, uid in profile_pairs])
            if profile_pairs
            else None
        )
        profile_rows = (
            (
                await session.execute(
                    select(User, ChannelIdentity)
                    .outerjoin(
                        ChannelIdentity,
                        and_(
                            ChannelIdentity.tenant_id == User.tenant_id,
                            ChannelIdentity.user_id == User.id,
                        ),
                    )
                    .where(profile_clause)
                )
            ).all()
            if profile_clause is not None
            else []
        )

    profiles = _profiles(profile_rows)
    steps_by_run: dict[str, list[AgentStep]] = defaultdict(list)
    for step in steps:
        steps_by_run[str(step.run_id)].append(step)

    events: list[dict[str, Any]] = []
    for call, run, step in model_rows:
        amount = _decimal(call.estimated_cost)
        cost_status = _provider_cost_status(call.metadata_json)
        user_key = _user_key(run.tenant_id, run.user_id)
        profile = _profile_for(profiles, user_key)
        events.append(
            {
                "id": str(call.id),
                "occurred_at": _timestamp(call.requested_at),
                "provider": call.provider,
                "product": call.model,
                "task": call.task_type,
                "tool": step.tool_name if step and step.tool_name else "model call",
                "tenant_id": str(run.tenant_id),
                "user_key": user_key,
                "user_id": str(run.user_id),
                "user_name": profile.get("display_name"),
                "contact": profile.get("contact"),
                "run_id": str(run.id),
                "step_id": str(call.step_id) if call.step_id else None,
                "amount_usd": amount,
                "source": "model_call",
                "calls": 1,
                "input_tokens": call.input_tokens,
                "output_tokens": call.output_tokens,
                "latency_ms": call.latency_ms,
                "retry_count": call.retry_count,
                "escalations": 1 if call.escalation_reason else 0,
                "request_id": call.provider_request_id,
                "error_code": call.error_code,
                "cost_status": cost_status,
                "priced": cost_status != UNKNOWN_COST_STATUS and amount > ZERO,
                "status": "success" if call.success else "failed",
            }
        )

    for row in recommendation_rows:
        provenance = row.data_provenance or {}
        amount = _decimal(provenance.get("provider_estimated_cost"))
        calls = int(provenance.get("provider_calls") or 0)
        if amount <= ZERO and calls <= 0:
            continue
        if task and task != "recommendation":
            continue
        if provider and provider.lower() not in {"google apis", "google_apis", "google"}:
            continue
        user_key = _user_key(row.tenant_id, row.user_id)
        profile = _profile_for(profiles, user_key)
        events.append(
            {
                "id": str(row.id),
                "occurred_at": _timestamp(row.created_at),
                "provider": "Google APIs",
                "product": "recommendation provider",
                "task": "recommendation",
                "tool": "recommendations",
                "tenant_id": str(row.tenant_id),
                "user_key": user_key,
                "user_id": str(row.user_id),
                "user_name": profile.get("display_name"),
                "contact": profile.get("contact"),
                "run_id": str(row.agent_run_id) if row.agent_run_id else None,
                "step_id": None,
                "amount_usd": amount,
                "source": "recommendation_estimate",
                "calls": calls,
                "input_tokens": 0,
                "output_tokens": 0,
                "latency_ms": 0,
                "retry_count": 0,
                "escalations": 0,
                "request_id": None,
                "error_code": None,
                "cost_status": "known",
                "priced": amount > ZERO,
                "status": row.status,
            }
        )

    report = aggregate_cost_events(events, days=days)
    run_summaries = _run_summaries(run_rows, events, steps_by_run, profiles)
    if provider or task or status:
        matching_run_ids = {str(event["run_id"]) for event in events if event.get("run_id")}
        run_summaries = [run for run in run_summaries if run["id"] in matching_run_ids]
    user_summaries = _user_summaries(events, run_summaries, profiles)
    report["filters"] = {
        "days": days,
        "user_id": str(user_id) if user_id else None,
        "provider": provider,
        "task": task,
        "status": status,
    }
    report["users"] = user_summaries
    report["runs"] = run_summaries[:50]
    report["totals"]["runs"] = len(run_summaries)
    report["totals"]["users"] = len(user_summaries)
    report["privacy"] = {
        "raw_inputs_outputs": "withheld",
        "trace_fields": "metadata, timing, status, and redaction flags only",
        "contacts": "visible only inside the authenticated admin surface",
    }
    return report


async def build_run_trace(session_factory: Any, run_id: UUID) -> dict[str, Any] | None:
    """Return a safe, metadata-only trace for one authenticated admin run view."""

    async with session_factory() as session:
        run = await session.scalar(select(AgentRun).where(AgentRun.id == run_id))
        if run is None:
            return None
        steps = (
            await session.scalars(
                select(AgentStep)
                .where(AgentStep.tenant_id == run.tenant_id, AgentStep.run_id == run.id)
                .order_by(AgentStep.sequence)
            )
        ).all()
        calls = (
            await session.scalars(
                select(ModelCall)
                .where(ModelCall.tenant_id == run.tenant_id, ModelCall.run_id == run.id)
                .order_by(ModelCall.requested_at)
            )
        ).all()
        recommendations = (
            await session.scalars(
                select(RecommendationRequestRecord)
                .where(
                    RecommendationRequestRecord.tenant_id == run.tenant_id,
                    RecommendationRequestRecord.agent_run_id == run.id,
                )
                .order_by(RecommendationRequestRecord.created_at)
            )
        ).all()
        profile_rows = (
            await session.execute(
                select(User, ChannelIdentity)
                .outerjoin(
                    ChannelIdentity,
                    and_(
                        ChannelIdentity.tenant_id == User.tenant_id,
                        ChannelIdentity.user_id == User.id,
                    ),
                )
                .where(User.tenant_id == run.tenant_id, User.id == run.user_id)
            )
        ).all()

    profiles = _profiles(profile_rows)
    events = [
        {
            "run_id": str(run.id),
            "user_key": _user_key(run.tenant_id, run.user_id),
            "user_id": str(run.user_id),
            "source": "model_call",
            "amount_usd": _decimal(call.estimated_cost),
            "calls": 1,
            "input_tokens": call.input_tokens,
            "output_tokens": call.output_tokens,
            "latency_ms": call.latency_ms,
            "retry_count": call.retry_count,
            "escalations": 1 if call.escalation_reason else 0,
            "status": "success" if call.success else "failed",
            "cost_status": _provider_cost_status(call.metadata_json),
            "priced": _provider_cost_status(call.metadata_json) != UNKNOWN_COST_STATUS
            and _decimal(call.estimated_cost) > ZERO,
            "occurred_at": _timestamp(call.requested_at),
            "product": call.model,
            "provider": call.provider,
        }
        for call in calls
    ]
    for recommendation in recommendations:
        provenance = recommendation.data_provenance or {}
        events.append(
            {
                "run_id": str(run.id),
                "user_key": _user_key(run.tenant_id, run.user_id),
                "user_id": str(run.user_id),
                "source": "recommendation_estimate",
                "amount_usd": _decimal(provenance.get("provider_estimated_cost")),
                "calls": int(provenance.get("provider_calls") or 0),
                "input_tokens": 0,
                "output_tokens": 0,
                "latency_ms": 0,
                "retry_count": 0,
                "escalations": 0,
                "status": recommendation.status,
                "cost_status": "known",
                "priced": _decimal(provenance.get("provider_estimated_cost")) > ZERO,
                "occurred_at": _timestamp(recommendation.created_at),
                "product": "recommendation provider",
                "provider": "Google APIs",
            }
        )

    summary = _run_summaries([run], events, {str(run.id): steps}, profiles)[0]
    calls_by_step = {str(call.step_id): call for call in calls if call.step_id}
    timeline: list[dict[str, Any]] = []
    for step in steps:
        call = calls_by_step.get(str(step.id))
        call_cost_unavailable = bool(
            call and _provider_cost_status(call.metadata_json) == UNKNOWN_COST_STATUS
        )
        timeline.append(
            {
                "sequence": step.sequence,
                "kind": step.kind,
                "tool": step.tool_name,
                "outcome": step.outcome_type,
                "created_at": _timestamp(step.created_at),
                "contains_pii": bool(step.contains_pii),
                "redaction_status": step.redaction_status,
                "model": call.model if call else None,
                "provider": call.provider if call else None,
                "latency_ms": call.latency_ms if call else None,
                "cost_usd": (
                    None
                    if call_cost_unavailable
                    else (_money(_decimal(call.estimated_cost)) if call else "0.00000000")
                ),
                "cost_status": (
                    UNAVAILABLE_COST_STATUS
                    if call_cost_unavailable
                    else ("estimated" if call else "not_applicable")
                ),
                "status": "success"
                if call and call.success
                else ("failed" if call else "recorded"),
                "retry_count": call.retry_count if call else 0,
                "provider_request_id": call.provider_request_id if call else None,
                "error_code": call.error_code if call else None,
            }
        )
    for recommendation in recommendations:
        provenance = recommendation.data_provenance or {}
        timeline.append(
            {
                "sequence": None,
                "kind": "provider_request",
                "tool": "recommendations",
                "outcome": recommendation.status,
                "created_at": _timestamp(recommendation.created_at),
                "contains_pii": True,
                "redaction_status": "withheld",
                "model": None,
                "provider": "Google APIs",
                "latency_ms": None,
                "cost_usd": _money(_decimal(provenance.get("provider_estimated_cost"))),
                "cost_status": "estimated",
                "status": recommendation.status,
                "retry_count": 0,
                "provider_request_id": None,
                "error_code": None,
                "retrieved_count": recommendation.retrieved_count,
                "filtered_count": recommendation.filtered_count,
                "pack_id": recommendation.pack_id,
                "ranking_version": recommendation.ranking_version,
            }
        )
    timeline.sort(key=lambda item: str(item.get("created_at") or ""))
    return {
        "run": summary,
        "timeline": timeline,
        "privacy": {
            "raw_inputs_outputs": "withheld",
            "reason": (
                "Trace view exposes operational metadata, not user content or hidden reasoning."
            ),
        },
    }


__all__ = ["aggregate_cost_events", "build_cost_report", "build_run_trace"]
