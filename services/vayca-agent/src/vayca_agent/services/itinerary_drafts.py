"""Durable, versioned itinerary drafts backed by conversation metadata."""

from __future__ import annotations

import copy
from collections.abc import Mapping
from datetime import UTC, date, datetime, timedelta
from typing import Any
from uuid import NAMESPACE_URL, UUID, uuid5
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field

from vayca_agent.db.models import Conversation
from vayca_agent.db.repositories import TenantScopeError

DRAFT_SCHEMA = "itinerary-draft.v1"
PROVENANCE_SCHEMA = "itinerary-draft-provenance.v1"


class DraftDayApproval(BaseModel):
    """Binding and idempotency data for one server-side day approval."""

    model_config = ConfigDict(extra="forbid")

    draft_version: int = Field(ge=1)
    request_id: UUID
    trip_id: UUID | None = None
    actor_user_id: UUID | None = None
    access_id: UUID | None = None
    access_mode: str | None = Field(default=None, pattern="^(owner|edit)$")


def _copy(value: Any) -> Any:
    return copy.deepcopy(value)


def _string(value: Any) -> str | None:
    return value.strip() if isinstance(value, str) and value.strip() else None


def _same_stop_text(value: Any) -> str:
    return " ".join(str(value or "").casefold().split())


def _draft_identifier(tenant_id: UUID, trip_id: UUID, candidate: Mapping[str, Any]) -> str:
    recommendation = candidate.get("recommendation")
    recommendation = recommendation if isinstance(recommendation, Mapping) else {}
    request_id = _string(recommendation.get("request_id"))
    seed = request_id or _string(candidate.get("checked_at")) or "legacy-snapshot"
    return str(uuid5(NAMESPACE_URL, f"vayca:{tenant_id}:itinerary-draft:{trip_id}:{seed}"))


def _option_provenance(option: Mapping[str, Any]) -> dict[str, Any]:
    existing = option.get("provenance")
    provenance = dict(existing) if isinstance(existing, Mapping) else {}
    provenance.update(
        {
            "schema": PROVENANCE_SCHEMA,
            "source_url": _string(option.get("source_url")),
            "source_title": _string(option.get("source_title")),
            "verification_level": _string(option.get("verification_level")) or "unknown",
        }
    )
    for key in ("provider", "provider_id", "place_id"):
        value = _string(option.get(key))
        if value is not None:
            provenance[key] = value
    for key in ("destination_leg", "destination_leg_index"):
        value = option.get(key)
        if value is not None:
            provenance[key] = value
    return provenance


def _draft_provenance(
    candidate: Mapping[str, Any],
    *,
    tenant_id: UUID,
    actor_user_id: UUID,
    trip_id: UUID,
    frozen_at: str,
) -> dict[str, Any]:
    existing = candidate.get("provenance")
    provenance = dict(existing) if isinstance(existing, Mapping) else {}
    recommendation = candidate.get("recommendation")
    recommendation = recommendation if isinstance(recommendation, Mapping) else {}
    provenance.update(
        {
            "schema": PROVENANCE_SCHEMA,
            "source": "recommendation_pipeline",
            "trip_id": str(trip_id),
            "actor_user_id": str(actor_user_id),
            "tenant_id": str(tenant_id),
            "retrieved_at": candidate.get("checked_at"),
            "frozen_at": frozen_at,
            "recommendation_request_id": recommendation.get("request_id"),
            "pack": {
                "id": recommendation.get("pack_id"),
                "version": recommendation.get("pack_version"),
            },
            "ranking": {
                "strategy": recommendation.get("ranking_strategy"),
                "version": recommendation.get("ranking_version"),
                "profile": recommendation.get("ranking_profile"),
            },
            "policy": {
                "name": recommendation.get("policy"),
                "version": recommendation.get("policy_version"),
            },
            "scheduler": {"name": "build_day_draft", "version": "deterministic-v1"},
        }
    )
    return provenance


def _has_version_and_id(draft: Mapping[str, Any]) -> bool:
    identifier = draft.get("draft_id") or draft.get("id")
    return bool(_string(identifier)) and type(draft.get("version")) is int and draft["version"] >= 1


def _valid_payload(draft: Any) -> bool:
    if not isinstance(draft, Mapping) or not isinstance(draft.get("options"), list):
        return False
    itinerary = draft.get("itinerary")
    return isinstance(itinerary, Mapping) and isinstance(itinerary.get("days"), list)


def freeze_draft(
    candidate: Mapping[str, Any],
    *,
    tenant_id: UUID,
    actor_user_id: UUID,
    trip_id: UUID,
    now: datetime | None = None,
) -> tuple[dict[str, Any], bool]:
    """Return one immutable scheduler result, promoting legacy metadata once."""

    if not _valid_payload(candidate):
        raise ValueError("The itinerary draft is incomplete and needs to be rebuilt in WhatsApp.")
    stored = _copy(dict(candidate))
    stored_trip_id = stored.get("trip_id")
    if stored_trip_id is not None and stored_trip_id != str(trip_id):
        raise TenantScopeError("itinerary draft is not in trip scope")
    if stored.get("id") and stored.get("draft_id") and stored["id"] != stored["draft_id"]:
        raise ValueError("The itinerary draft has conflicting identities.")
    changed = not _has_version_and_id(stored)
    current = now or datetime.now(UTC)
    frozen_at = _string(stored.get("frozen_at")) or current.isoformat()
    identifier = _string(stored.get("draft_id")) or _string(stored.get("id"))
    if identifier is None:
        identifier = _draft_identifier(tenant_id, trip_id, stored)
    try:
        UUID(identifier)
    except ValueError as exc:
        if changed:
            identifier = _draft_identifier(tenant_id, trip_id, stored)
        else:
            raise ValueError("The itinerary draft has an invalid identity.") from exc
    version = stored.get("version") if type(stored.get("version")) is int else 1
    if version < 1:
        raise ValueError("The itinerary draft has an invalid version.")
    if stored.get("trip_id") != str(trip_id):
        changed = True
    options = []
    for option in stored["options"]:
        if not isinstance(option, Mapping):
            raise ValueError("The itinerary draft contains an invalid source option.")
        item = _copy(dict(option))
        item["provenance"] = _option_provenance(item)
        options.append(item)
    if options != stored["options"]:
        changed = True
    provenance = _draft_provenance(
        stored,
        tenant_id=tenant_id,
        actor_user_id=actor_user_id,
        trip_id=trip_id,
        frozen_at=frozen_at,
    )
    if stored.get("provenance") != provenance:
        changed = True
    if any(
        stored.get(key) != value
        for key, value in (
            ("schema", DRAFT_SCHEMA),
            ("id", identifier),
            ("draft_id", identifier),
            ("version", version),
            ("frozen_at", frozen_at),
        )
    ):
        changed = True
    stored.update(
        {
            "schema": DRAFT_SCHEMA,
            "id": identifier,
            "draft_id": identifier,
            "version": version,
            "trip_id": str(trip_id),
            "frozen_at": frozen_at,
            "provenance": provenance,
            "options": options,
        }
    )
    if stored.get("status") != "review":
        stored["status"] = "review"
        changed = True
    return stored, changed


def evolve_draft(
    draft: Mapping[str, Any],
    *,
    options: list[Mapping[str, Any]],
    itinerary: Mapping[str, Any],
    actor_user_id: UUID,
    operation: str,
    details: Mapping[str, Any] | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Advance a frozen draft without invoking a provider or changing its identity."""

    current = now or datetime.now(UTC)
    version = draft.get("version")
    if type(version) is not int or version < 1:
        raise ValueError("The itinerary draft has no usable version.")
    result = _copy(dict(draft))
    result["options"] = [
        {**_copy(dict(option)), "provenance": _option_provenance(option)} for option in options
    ]
    result["itinerary"] = _copy(dict(itinerary))
    result["version"] = version + 1
    identifier = _string(result.get("draft_id")) or _string(result.get("id"))
    if identifier is None:
        raise ValueError("The itinerary draft has no usable identity.")
    result["id"] = identifier
    result["draft_id"] = identifier
    provenance = dict(result.get("provenance") or {})
    provenance.update(
        {
            "schema": PROVENANCE_SCHEMA,
            "actor_user_id": str(actor_user_id),
            "updated_at": current.isoformat(),
            "parent_version": version,
            "change": {"operation": operation, **dict(details or {})},
        }
    )
    result["provenance"] = provenance
    result["updated_at"] = current.isoformat()
    return result


def store_draft(conversation: Conversation, trip_id: UUID, draft: Mapping[str, Any]) -> None:
    metadata = dict(conversation.metadata_json or {})
    drafts = dict(metadata.get("itinerary_drafts") or {})
    drafts[str(trip_id)] = _copy(dict(draft))
    metadata["itinerary_drafts"] = drafts
    conversation.metadata_json = metadata


async def get_or_freeze_draft(
    repo,
    conversation: Conversation | None,
    *,
    tenant_id: UUID,
    actor_user_id: UUID,
    trip_id: UUID,
    fallback: Mapping[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Read a stored draft, promoting one legacy result under the caller's lock."""

    if conversation is None:
        return None
    metadata = dict(conversation.metadata_json or {})
    drafts = metadata.get("itinerary_drafts")
    drafts = drafts if isinstance(drafts, Mapping) else {}
    draft_key = str(trip_id)
    from_stored_metadata = draft_key in drafts
    candidate = drafts.get(draft_key)
    if candidate is None and not from_stored_metadata:
        candidate = fallback
    if candidate is None:
        if not from_stored_metadata:
            return None
        candidate = {}
    try:
        draft, changed = freeze_draft(
            candidate,
            tenant_id=tenant_id,
            actor_user_id=actor_user_id,
            trip_id=trip_id,
        )
    except (TenantScopeError, ValueError) as exc:
        if from_stored_metadata:
            quarantine = dict(metadata.get("itinerary_draft_quarantine") or {})
            quarantine[str(trip_id)] = {
                "quarantined_at": datetime.now(UTC).isoformat(),
                "reason": str(exc),
                "legacy": not _has_version_and_id(candidate)
                if isinstance(candidate, Mapping)
                else True,
                "draft": _copy(candidate),
            }
            metadata["itinerary_draft_quarantine"] = quarantine
            remaining = dict(drafts)
            remaining.pop(str(trip_id), None)
            metadata["itinerary_drafts"] = remaining
            conversation.metadata_json = metadata
            await repo.create_audit_log(
                tenant_id,
                actor_user_id=actor_user_id,
                event_type="agent.plan_draft_quarantined",
                entity_type="trip",
                entity_id=trip_id,
                details={"trip_id": str(trip_id), "reason": str(exc)},
            )
        return None
    if not changed:
        return draft
    store_draft(conversation, trip_id, draft)
    await repo.create_audit_log(
        tenant_id,
        actor_user_id=actor_user_id,
        event_type="agent.plan_draft_frozen",
        entity_type="trip",
        entity_id=trip_id,
        details={
            "trip_id": str(trip_id),
            "draft_id": draft["draft_id"],
            "version": draft["version"],
            "source": "legacy_metadata" if from_stored_metadata else "recommendation_options",
        },
    )
    return draft


def _approval_key(draft_id: str, version: int, day: date) -> str:
    return f"{draft_id}:{version}:{day.isoformat()}"


def _approval_result(
    agenda_result: Mapping[str, Any],
    *,
    draft_id: str,
    draft_version: int,
    day: date,
    approval: Mapping[str, Any],
    already_applied: bool,
) -> dict[str, Any]:
    return {
        "status": "approved",
        "already_applied": already_applied,
        "draft_id": draft_id,
        "draft_version": draft_version,
        "day": day.isoformat(),
        "approval": _copy(dict(approval)),
        "trip": agenda_result["trip"],
        "items": agenda_result["items"],
        "warnings": agenda_result["warnings"],
    }


def _link_approved_items(
    conversation: Conversation,
    trip_id: UUID,
    draft: Mapping[str, Any],
    day: date,
    item_ids: list[str],
) -> None:
    """Link persisted approvals into the frozen day projection without rescheduling it."""

    itinerary = draft.get("itinerary")
    days = itinerary.get("days") if isinstance(itinerary, Mapping) else None
    if not isinstance(days, list):
        return
    linked_days = []
    changed = False
    matched = False
    day_value = day.isoformat()
    for record in days:
        if not isinstance(record, Mapping) or record.get("date") != day_value:
            linked_days.append(record)
            continue
        matched = True
        linked = _copy(dict(record))
        existing = linked.get("existing_item_ids")
        existing = list(existing) if isinstance(existing, list) else []
        for item_id in item_ids:
            if item_id not in existing:
                existing.append(item_id)
        if linked.get("existing_item_ids") != existing:
            linked["existing_item_ids"] = existing
            changed = True
        linked_days.append(linked)
    if not matched or not changed:
        return
    updated = _copy(dict(draft))
    updated["itinerary"] = {**dict(itinerary), "days": linked_days}
    store_draft(conversation, trip_id, updated)


def _overlap(left_start: datetime, left_end: datetime, right_start: datetime, right_end: datetime):
    return left_start < right_end and right_start < left_end


def _same_saved_stop(item: Mapping[str, Any], plan, start: datetime, end: datetime) -> bool:
    """Recognize a saved stop already represented by a stale frozen draft."""

    if item.get("status") == "cancelled" or item.get("kind") != plan.kind:
        return False
    if _same_stop_text(item.get("title")) != _same_stop_text(plan.title):
        return False
    same_place = (
        (
            bool(plan.place_id)
            and bool(item.get("place_id"))
            and _same_stop_text(item.get("place_id")) == _same_stop_text(plan.place_id)
        )
        or (
            bool(plan.location)
            and bool(item.get("location"))
            and _same_stop_text(item.get("location")) == _same_stop_text(plan.location)
        )
        or not any((plan.place_id, item.get("place_id"), plan.location, item.get("location")))
    )
    if not same_place:
        return False
    try:
        item_start = datetime.fromisoformat(item["starts_at"])
        item_end = datetime.fromisoformat(item["ends_at"])
    except (KeyError, TypeError, ValueError):
        return False
    return _overlap(start, end, item_start, item_end)


def _build_plan(
    option: Mapping[str, Any],
    stop: Mapping[str, Any],
    *,
    day: date,
    draft: Mapping[str, Any],
    data: DraftDayApproval,
    trip_id: UUID,
    user_id: UUID,
    timezone: str,
):
    from .plans import PlanCreate

    source_url = _string(option.get("source_url"))
    if source_url is None:
        raise ValueError("Every approved stop must retain its source URL.")
    starts_value = _string(stop.get("starts_local"))
    if starts_value is None:
        raise ValueError("Every approved stop must retain its local start time.")
    try:
        starts_local = datetime.fromisoformat(starts_value)
    except ValueError as exc:
        raise ValueError("The draft contains an invalid local start time.") from exc
    if starts_local.tzinfo is not None or starts_local.date() != day:
        raise ValueError("The draft contains a start time outside the approved day.")
    duration = stop.get("visit_minutes")
    if type(duration) is not int or duration < 1:
        ends_value = _string(stop.get("ends_local"))
        try:
            duration = int((datetime.fromisoformat(ends_value) - starts_local).total_seconds() / 60)
        except (TypeError, ValueError):
            duration = 0
    if duration < 1:
        raise ValueError("Every approved stop must have a positive visit duration.")
    plan_timezone = _string(stop.get("timezone")) or timezone
    kind = _string(option.get("kind")) or "activity"
    if kind not in {"dining", "activity", "hotel", "transit", "other"}:
        raise ValueError("The draft contains an unsupported plan type.")
    location = _string(option.get("location")) or ""
    provenance = {
        "schema": PROVENANCE_SCHEMA,
        "source": "itinerary_draft",
        "draft_id": draft["draft_id"],
        "draft_version": draft["version"],
        "option_index": stop["option_index"],
        "source_url": source_url,
        "source_title": _string(option.get("source_title")),
        "verification_level": _string(option.get("verification_level")) or "unknown",
        "approved_by": str(user_id),
        "trip_id": str(trip_id),
        "recommendation_request_id": (draft.get("provenance") or {}).get(
            "recommendation_request_id"
        ),
    }
    option_provenance = option.get("provenance")
    if isinstance(option_provenance, Mapping):
        for key in ("provider", "provider_id"):
            value = _string(option_provenance.get(key))
            if value is not None:
                provenance[key] = value
    canonical_place_id = _string(option.get("canonical_place_id"))
    if canonical_place_id:
        try:
            provenance["canonical_place_id"] = str(UUID(canonical_place_id))
        except ValueError:
            pass
    for key in ("destination_leg", "destination_leg_index"):
        value = option.get(key)
        if value is not None:
            provenance[key] = value
    note = "\n".join(
        part
        for part in (
            _string(option.get("description")),
            f"Suggested day: {day.isoformat()}",
            "Provisional timing; confirm hours and travel.",
            _string(option.get("reason")),
            f"Source: {source_url}",
        )
        if part
    )[:1000]
    return PlanCreate(
        title=_string(option.get("title")) or "Suggested stop",
        kind=kind,
        status="planned",
        location=location,
        place_id=_string(option.get("place_id")) or _string(option.get("google_place_id")),
        latitude=option.get("latitude"),
        longitude=option.get("longitude"),
        starts_local=starts_local,
        duration_minutes=duration,
        travel_minutes=stop.get("travel_minutes"),
        travel_mode=stop.get("travel_mode"),
        travel_source=_string(stop.get("travel_source")),
        timezone=plan_timezone,
        note=note,
        provenance=provenance,
        request_id=uuid5(
            NAMESPACE_URL,
            f"vayca:itinerary-approval:{data.request_id}:{stop['option_index']}",
        ),
        trip_id=trip_id,
        actor_user_id=user_id,
        access_id=data.access_id,
        access_mode=data.access_mode,
    )


async def approve_day(
    repo,
    conversation: Conversation,
    *,
    tenant_id: UUID,
    user_id: UUID,
    trip_id: UUID,
    draft: Mapping[str, Any],
    draft_id: UUID,
    day: date,
    data: DraftDayApproval,
    access_id: UUID | None = None,
    access_mode: str = "owner",
) -> dict[str, Any]:
    """Materialize one stored day in one transaction, with replay-safe metadata."""

    from .plans import PlanConflict, agenda, save_plan, validate_operation_binding

    validate_operation_binding(
        data,
        trip_id=trip_id,
        user_id=user_id,
        access_id=access_id,
        access_mode=access_mode,
    )
    data = data.model_copy(
        update={
            "trip_id": trip_id,
            "actor_user_id": user_id,
            "access_id": access_id,
            "access_mode": access_mode,
        }
    )

    identifier = _string(draft.get("draft_id")) or _string(draft.get("id"))
    if identifier != str(draft_id):
        raise TenantScopeError("itinerary draft is not in trip scope")
    if data.draft_version != draft.get("version"):
        raise PlanConflict("This draft changed. Refresh it before approving the day.")
    metadata = dict(conversation.metadata_json or {})
    approvals = dict(metadata.get("itinerary_approvals") or {})
    key = _approval_key(identifier, data.draft_version, day)
    existing = approvals.get(key)
    if existing is not None:
        if existing.get("request_id") != str(data.request_id):
            raise PlanConflict("This day is already approved. Refresh the itinerary.")
        _link_approved_items(
            conversation,
            trip_id,
            draft,
            day,
            existing.get("item_ids") if isinstance(existing.get("item_ids"), list) else [],
        )
        return _approval_result(
            await agenda(repo, tenant_id, user_id, trip_id),
            draft_id=identifier,
            draft_version=data.draft_version,
            day=day,
            approval=existing,
            already_applied=True,
        )
    for record in approvals.values():
        if isinstance(record, Mapping) and record.get("request_id") == str(data.request_id):
            raise PlanConflict("This approval request was already used for another day.")
    itinerary = draft.get("itinerary")
    days = itinerary.get("days") if isinstance(itinerary, Mapping) else None
    day_record = next(
        (
            item
            for item in days or []
            if isinstance(item, Mapping) and item.get("date") == day.isoformat()
        ),
        None,
    )
    if day_record is None:
        raise ValueError("That day is not part of this draft.")
    options = draft.get("options")
    if not isinstance(options, list):
        raise ValueError("The itinerary draft has no source options.")
    schedule = day_record.get("schedule")
    if not isinstance(schedule, list) or not schedule:
        raise ValueError("There are no scheduled stops to approve on this day.")
    option_indices = day_record.get("option_indices") or []
    if len({stop.get("option_index") for stop in schedule if isinstance(stop, Mapping)}) != len(
        schedule
    ) or any(stop.get("option_index") not in option_indices for stop in schedule):
        raise ValueError("The draft day has an invalid schedule.")
    current = await agenda(repo, tenant_id, user_id, trip_id)
    plans = []
    already_saved_ids = []
    for stop in schedule:
        if not isinstance(stop, Mapping):
            raise ValueError("The draft day has an invalid schedule.")
        index = stop.get("option_index")
        if type(index) is not int or index < 0 or index >= len(options):
            raise ValueError("The draft day references an invalid source option.")
        option = options[index]
        if not isinstance(option, Mapping):
            raise ValueError("The draft day references an invalid source option.")
        plan = _build_plan(
            option,
            stop,
            day=day,
            draft=draft,
            data=data,
            trip_id=trip_id,
            user_id=user_id,
            timezone=current["trip"]["timezone"],
        )
        start = plan.starts_local.replace(tzinfo=ZoneInfo(plan.timezone)).astimezone(UTC)
        end = start + timedelta(minutes=plan.duration_minutes)
        existing = next(
            (item for item in current["items"] if _same_saved_stop(item, plan, start, end)),
            None,
        )
        if existing is not None:
            already_saved_ids.append(existing["id"])
            continue
        plans.append((plan, start, end))
    existing_intervals = []
    for item in current["items"]:
        if (
            item.get("status") == "cancelled"
            or not item.get("starts_at")
            or not item.get("ends_at")
        ):
            continue
        existing_intervals.append(
            (
                datetime.fromisoformat(item["starts_at"]),
                datetime.fromisoformat(item["ends_at"]),
                item["title"],
            )
        )
    proposed_intervals = []
    for plan, start, end in plans:
        if any(_overlap(start, end, left, right) for left, right, _ in existing_intervals):
            raise PlanConflict("The saved itinerary changed and this day no longer fits.")
        if any(_overlap(start, end, left, right) for left, right in proposed_intervals):
            raise PlanConflict("The draft contains overlapping stops.")
        proposed_intervals.append((start, end))
    saved = []
    for plan, _, _ in plans:
        saved.append(
            await save_plan(
                repo,
                tenant_id,
                user_id,
                trip_id,
                plan,
                request_id=plan.request_id,
            )
        )
    approval = {
        "request_id": str(data.request_id),
        "draft_id": identifier,
        "draft_version": data.draft_version,
        "trip_id": str(trip_id),
        "day": day.isoformat(),
        "actor_user_id": str(user_id),
        "access_id": str(data.access_id) if data.access_id else None,
        "item_ids": list(dict.fromkeys(already_saved_ids + [item["id"] for item in saved])),
        "approved_at": datetime.now(UTC).isoformat(),
    }
    approvals[key] = approval
    metadata["itinerary_approvals"] = approvals
    conversation.metadata_json = metadata
    _link_approved_items(conversation, trip_id, draft, day, approval["item_ids"])
    await repo.create_audit_log(
        tenant_id,
        actor_user_id=user_id,
        event_type="agent.plan_day_approved",
        entity_type="trip",
        entity_id=trip_id,
        details={
            "trip_id": str(trip_id),
            "day": day.isoformat(),
            "draft_id": identifier,
            "draft_version": data.draft_version,
            "request_id": str(data.request_id),
            "item_ids": approval["item_ids"],
            "provenance": (draft.get("provenance") or {}),
        },
    )
    return _approval_result(
        await agenda(repo, tenant_id, user_id, trip_id),
        draft_id=identifier,
        draft_version=data.draft_version,
        day=day,
        approval=approval,
        already_applied=False,
    )


__all__ = [
    "DRAFT_SCHEMA",
    "DraftDayApproval",
    "PROVENANCE_SCHEMA",
    "approve_day",
    "evolve_draft",
    "freeze_draft",
    "get_or_freeze_draft",
    "store_draft",
]
