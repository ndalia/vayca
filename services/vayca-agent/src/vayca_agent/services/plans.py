"""Owned trip plans and revocable editor grants on existing canonical records."""

import hashlib
import json
import secrets
from copy import deepcopy
from datetime import UTC, date, datetime, timedelta
from typing import Any, Literal
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from sqlalchemy import select

from vayca_agent.db.models import (
    AuditLog,
    Conversation,
    PlaceExternalIdentity,
    RecommendationCandidateRecord,
    RecommendationRequestRecord,
    TripItem,
)
from vayca_agent.db.repositories import TenantScopeError
from vayca_agent.domain.enums import TripItemKind


class PlanInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    title: str = Field(min_length=1, max_length=200)
    kind: Literal["dining", "activity", "hotel", "transit", "other"] = "activity"
    status: Literal["idea", "planned", "booked", "cancelled"] = "planned"
    location: str = Field(default="", max_length=300)
    place_id: str | None = Field(default=None, max_length=500)
    latitude: float | None = Field(default=None, ge=-90, le=90)
    longitude: float | None = Field(default=None, ge=-180, le=180)
    starts_local: datetime | None = None
    duration_minutes: int | None = Field(default=None, ge=1, le=10080)
    travel_minutes: int | None = Field(default=None, ge=0, le=10080)
    travel_mode: Literal["walking", "transit", "driving", "metro", "bus"] | None = None
    travel_source: str | None = Field(default=None, max_length=80)
    timezone: str = Field(min_length=1, max_length=100)
    note: str = Field(default="", max_length=1000)
    provenance: dict[str, Any] = Field(default_factory=dict)
    trip_id: UUID | None = None
    actor_user_id: UUID | None = None
    access_id: UUID | None = None
    access_mode: Literal["owner", "edit", "view"] | None = None

    @field_validator("timezone")
    @classmethod
    def valid_zone(cls, value):
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError("Use an IANA timezone such as America/Los_Angeles") from exc
        return value

    @model_validator(mode="after")
    def valid_clock(self):
        if self.starts_local is not None:
            if self.starts_local.tzinfo is not None:
                raise ValueError("Use a local clock time without an offset; timezone is separate")
            zone = ZoneInfo(self.timezone)
            a = self.starts_local.replace(tzinfo=zone, fold=0)
            b = self.starts_local.replace(tzinfo=zone, fold=1)
            if a.utcoffset() != b.utcoffset():
                raise ValueError("This clock time is ambiguous or missing during daylight saving")
            if a.astimezone(UTC).astimezone(zone).replace(tzinfo=None) != self.starts_local:
                raise ValueError("This local time does not exist")
        return self

    @model_validator(mode="after")
    def valid_coordinates(self):
        if (self.latitude is None) != (self.longitude is None):
            raise ValueError("latitude and longitude must be provided together")
        return self


class PlanEdit(PlanInput):
    expected_revision: datetime
    request_id: UUID | None = None


class PlanCreate(PlanInput):
    request_id: UUID


class PlanReorder(BaseModel):
    model_config = ConfigDict(extra="forbid")
    day: date
    item_ids: list[UUID] = Field(min_length=1, max_length=100)
    expected_revision: datetime
    request_id: UUID
    recalculate: bool = False
    move_item_id: UUID | None = None
    target_day: date | None = None
    trip_id: UUID | None = None
    actor_user_id: UUID | None = None
    access_id: UUID | None = None
    access_mode: Literal["owner", "edit", "view"] | None = None


class PlanUndo(BaseModel):
    model_config = ConfigDict(extra="forbid")
    snapshot_id: UUID
    expected_revision: datetime
    request_id: UUID
    trip_id: UUID | None = None
    actor_user_id: UUID | None = None
    access_id: UUID | None = None
    access_mode: Literal["owner", "edit", "view"] | None = None


class PlanConflict(ValueError):
    pass


def validate_operation_binding(data, *, trip_id, user_id, access_id, access_mode):
    """Reject a queued operation replayed under a different trip or capability."""

    expected = {
        "trip_id": trip_id,
        "actor_user_id": user_id,
        "access_id": access_id,
        "access_mode": access_mode,
    }
    for field, value in expected.items():
        supplied = getattr(data, field, None)
        if supplied is not None and supplied != value:
            raise TenantScopeError(f"{field} is not in the current itinerary scope")


async def owned_trip(repo, tenant_id, user_id, trip_id):
    trip = await repo.get_trip(tenant_id, trip_id)
    if trip is None or trip.owner_user_id != user_id:
        raise TenantScopeError("trip not available")
    return trip


async def authorized_trip(repo, tenant_id, user_id, trip_id, *, required="view"):
    from .social import trip_access

    return await trip_access(repo, tenant_id, user_id, trip_id, required=required)


async def _verified_canonical_place_id(repo, tenant_id, user_id, trip_id, data):
    provenance = data.provenance
    schema = provenance.get("schema")
    if schema == "itinerary-draft-provenance.v1":
        if provenance.get("source") != "itinerary_draft":
            return None
    elif schema != "itinerary-replan-provenance.v1":
        return None
    try:
        request_id = UUID(str(provenance["recommendation_request_id"]))
        canonical_place_id = UUID(str(provenance["canonical_place_id"]))
    except (KeyError, TypeError, ValueError):
        return None
    provider, provider_id = provenance.get("provider"), provenance.get("provider_id")
    if not isinstance(provider, str) or not isinstance(provider_id, str):
        return None
    candidate = await repo.session.scalar(
        select(RecommendationCandidateRecord)
        .join(
            RecommendationRequestRecord,
            RecommendationRequestRecord.id
            == RecommendationCandidateRecord.recommendation_request_id,
        )
        .where(
            RecommendationCandidateRecord.tenant_id == tenant_id,
            RecommendationCandidateRecord.recommendation_request_id == request_id,
            RecommendationCandidateRecord.canonical_place_id == canonical_place_id,
            RecommendationRequestRecord.tenant_id == tenant_id,
            RecommendationRequestRecord.user_id == user_id,
            RecommendationRequestRecord.trip_id == trip_id,
        )
        .limit(1)
    )
    if candidate is None:
        return None
    if (candidate.provider, candidate.provider_id) != (provider, provider_id):
        identity = await repo.session.scalar(
            select(PlaceExternalIdentity).where(
                PlaceExternalIdentity.tenant_id == tenant_id,
                PlaceExternalIdentity.place_id == canonical_place_id,
                PlaceExternalIdentity.provider == provider,
                PlaceExternalIdentity.provider_place_id == provider_id,
            )
        )
        if identity is None:
            return None
    if data.place_id and data.place_id != provider_id:
        return None
    return str(canonical_place_id)


def item_view(row, default_timezone):
    from .trip_intake import _airports

    metadata = row.metadata_json or {}
    zone = (
        row.timezone
        or _airports().get(metadata.get("departure_airport"), {}).get("tz")
        or default_timezone
    )
    local = row.starts_at.astimezone(ZoneInfo(zone)) if row.starts_at else None
    arrival_zone = _airports().get(metadata.get("arrival_airport"), {}).get("tz") or zone
    end_local = row.ends_at.astimezone(ZoneInfo(arrival_zone)) if row.ends_at else None
    location = row.location or ""
    if row.kind == TripItemKind.FLIGHT and metadata.get("arrival_airport"):
        location = (
            f"{metadata.get('departure_airport') or location} → {metadata['arrival_airport']}"
        )
    duration = (
        int((row.ends_at - row.starts_at).total_seconds() / 60)
        if row.starts_at and row.ends_at
        else None
    )
    plan_order = metadata.get("plan_order")
    plan_order = (
        plan_order
        if type(plan_order) is int
        and local
        and metadata.get("plan_order_date") == local.date().isoformat()
        else None
    )
    return {
        "id": str(row.id),
        "title": row.title,
        "kind": row.kind.value,
        "status": metadata.get("plan_status", "imported"),
        "starts_local": local.replace(tzinfo=None).isoformat(timespec="minutes") if local else None,
        "starts_at": row.starts_at.isoformat() if row.starts_at else None,
        "ends_at": row.ends_at.isoformat() if row.ends_at else None,
        "ends_local": end_local.replace(tzinfo=None).isoformat(timespec="minutes")
        if end_local
        else None,
        "arrival_timezone": arrival_zone,
        "arrival_timezone_label": end_local.tzname() if end_local else None,
        "timezone": zone,
        "timezone_label": local.tzname() if local else None,
        "duration_minutes": duration,
        "travel_minutes": metadata.get("plan_travel_minutes"),
        "travel_mode": metadata.get("plan_travel_mode"),
        "travel_source": metadata.get("plan_travel_source"),
        "location": location,
        "place_id": metadata.get("place_id"),
        "latitude": metadata.get("latitude"),
        "longitude": metadata.get("longitude"),
        "note": metadata.get("plan_note", ""),
        "provenance": deepcopy(metadata.get("plan_provenance") or {}),
        "plan_order": plan_order,
        "revision": row.updated_at.isoformat(),
        "editable": metadata.get("plan_managed") is True,
    }


async def agenda(repo, tenant_id, user_id, trip_id, *, for_update=False):
    decision = await authorized_trip(repo, tenant_id, user_id, trip_id)
    trip = decision["trip"]
    if for_update:
        await repo.session.refresh(trip, with_for_update=True)
        rows = list(
            (
                await repo.session.execute(
                    select(TripItem)
                    .where(TripItem.tenant_id == tenant_id, TripItem.trip_id == trip_id)
                    .with_for_update()
                )
            ).scalars()
        )
    else:
        rows = await repo.list_trip_items(tenant_id, trip_id)
    revision_rows = rows
    owner = await repo.get_user(tenant_id, trip.owner_user_id)
    rows = [row for row in rows if not _is_hidden_duplicate(row)]
    items = [item_view(row, trip.timezone) for row in rows]
    if decision["mode"] not in {"owner", "edit"}:
        for item in items:
            item["editable"] = False
    items.sort(key=_agenda_sort_key)
    warnings = []
    scheduled = [item for item in items if item["starts_at"] and item["status"] != "cancelled"]
    chronological = sorted(scheduled, key=lambda item: item["starts_at"])
    for index, left in enumerate(chronological):
        if not left["ends_at"]:
            continue
        for right in chronological[index + 1 :]:
            if datetime.fromisoformat(right["starts_at"]) >= datetime.fromisoformat(
                left["ends_at"]
            ):
                break
            if _same_view_stop(left, right):
                continue
            warnings.append(f"Overlap: {left['title']} and {right['title']}")
    return {
        "trip": {
            "id": str(trip.id),
            "name": trip.name,
            "destination": trip.destination,
            "starts_on": trip.starts_on.isoformat(),
            "ends_on": trip.ends_on.isoformat(),
            "timezone": trip.timezone,
            "status": trip.status.value,
            "access_mode": decision["mode"],
            "can_share": trip.owner_user_id == user_id,
            "owner_label": owner.display_name if decision["mode"] != "owner" and owner else None,
            "actor_user_id": str(user_id),
            "access_id": str(decision["access_id"]) if decision["access_id"] else None,
            "revision": itinerary_revision(revision_rows, trip).isoformat(),
        },
        "items": items,
        "warnings": warnings[:10],
    }


def _agenda_sort_key(item):
    day = (item["starts_local"] or "9999").split("T", 1)[0]
    order = item.get("plan_order")
    return (
        day,
        0 if order is not None else 1,
        order if order is not None else item["starts_at"] or "9999",
        item["id"],
    )


def _coordinates(row):
    metadata = row.metadata_json or {}
    latitude, longitude = metadata.get("latitude"), metadata.get("longitude")
    if latitude is None or longitude is None:
        return None
    try:
        latitude, longitude = float(latitude), float(longitude)
    except (TypeError, ValueError):
        return None
    return (
        {"latitude": latitude, "longitude": longitude}
        if -90 <= latitude <= 90 and -180 <= longitude <= 180
        else None
    )


def _is_fixed(row):
    metadata = row.metadata_json or {}
    return (
        metadata.get("plan_managed") is not True
        or row.kind == TripItemKind.FLIGHT
        or metadata.get("plan_status", "imported") in {"booked", "cancelled"}
    )


def _is_hidden_duplicate(row):
    return (row.metadata_json or {}).get("plan_visibility") == "hidden_duplicate"


def _fingerprint_text(value):
    return " ".join(str(value or "").casefold().split())


def _instant_fingerprint(value):
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.astimezone(UTC).isoformat()


def _plan_duplicate_key(*, kind, title, location, place_id, starts_at, ends_at):
    place = _fingerprint_text(place_id) or _fingerprint_text(location)
    return (
        getattr(kind, "value", kind),
        _fingerprint_text(title),
        place,
        _instant_fingerprint(starts_at),
        _instant_fingerprint(ends_at),
    )


def _row_duplicate_key(row):
    metadata = row.metadata_json or {}
    return _plan_duplicate_key(
        kind=row.kind,
        title=row.title,
        location=row.location,
        place_id=metadata.get("place_id"),
        starts_at=row.starts_at,
        ends_at=row.ends_at,
    )


def _same_view_stop(left, right):
    """Do not call the same venue an itinerary overlap; duplicate review handles copies."""

    if left.get("kind") != right.get("kind") or _fingerprint_text(
        left.get("title")
    ) != _fingerprint_text(right.get("title")):
        return False
    left_place, right_place = left.get("place_id"), right.get("place_id")
    if left_place and right_place:
        if _fingerprint_text(left_place) == _fingerprint_text(right_place):
            return True
    if left.get("location") and right.get("location"):
        return _fingerprint_text(left.get("location")) == _fingerprint_text(right.get("location"))
    return not any((left_place, right_place, left.get("location"), right.get("location")))


def _row_created_key(row):
    created_at = getattr(row, "created_at", None) or datetime.min.replace(tzinfo=UTC)
    if created_at.tzinfo is None:
        created_at = created_at.replace(tzinfo=UTC)
    return created_at, str(row.id)


def _duplicate_groups(rows):
    grouped = {}
    for row in rows:
        metadata = row.metadata_json or {}
        if _is_hidden_duplicate(row) or metadata.get("plan_status", "imported") == "cancelled":
            continue
        grouped.setdefault(_row_duplicate_key(row), []).append(row)
    groups = []
    for candidates in grouped.values():
        if len(candidates) < 2:
            continue
        ordered = sorted(candidates, key=lambda row: (not _is_fixed(row), _row_created_key(row)))
        keep = ordered[0]
        duplicates = [row for row in ordered[1:] if not _is_fixed(row)]
        if duplicates:
            groups.append(
                {
                    "keep": keep,
                    "duplicates": duplicates,
                    "protected": [row for row in ordered[1:] if _is_fixed(row)],
                }
            )
    return sorted(groups, key=lambda group: _row_created_key(group["keep"]))


def duplicate_review(rows, timezone):
    return [
        {
            "keep": item_view(group["keep"], timezone),
            "duplicates": [item_view(row, timezone) for row in group["duplicates"]],
            "protected": [item_view(row, timezone) for row in group["protected"]],
        }
        for group in _duplicate_groups(rows)
    ]


def _snapshot_row(row):
    return {
        "id": str(row.id),
        "fixed": _is_fixed(row),
        "starts_at": row.starts_at.isoformat() if row.starts_at else None,
        "ends_at": row.ends_at.isoformat() if row.ends_at else None,
        "timezone": row.timezone,
        "metadata": deepcopy(row.metadata_json or {}),
    }


def itinerary_revision(rows, trip):
    """Return the revision shared by agenda reads and itinerary mutations."""

    return max((trip.updated_at, *(row.updated_at for row in rows)))


def _revision(rows, trip):
    return itinerary_revision(rows, trip)


def _same_instant(left, right):
    if left.tzinfo is None:
        left = left.replace(tzinfo=UTC)
    if right.tzinfo is None:
        right = right.replace(tzinfo=UTC)
    return left.astimezone(UTC) == right.astimezone(UTC)


def _change_from_audit(audit, *, already_applied=False):
    details = audit.details or {}
    return {
        "snapshot_id": str(audit.id),
        "snapshot_version": details.get("snapshot_version", 1),
        "before_revision": details.get("before_revision"),
        "after_revision": details.get("after_revision"),
        "undoable": details.get("undoable") is True,
        "already_applied": already_applied,
    }


def _validate_recalculated_rows(rows, day, default_timezone):
    intervals = []
    for row in rows:
        if row.starts_at is None or row.ends_at is None:
            continue
        zone = ZoneInfo(row.timezone or default_timezone)
        start_local = row.starts_at.astimezone(zone)
        end_local = row.ends_at.astimezone(zone)
        if start_local.date().isoformat() != day or end_local.date().isoformat() != day:
            raise PlanConflict("The selected order does not fit within this day.")
        for left_start, left_end in intervals:
            if left_start < row.ends_at and row.starts_at < left_end:
                raise PlanConflict("The selected order creates an overlapping itinerary.")
        intervals.append((row.starts_at, row.ends_at))


def _rows_for_day(rows, views, day):
    day = day.isoformat()
    return sorted(
        (
            row
            for row in rows
            if not _is_hidden_duplicate(row)
            and views[row.id]["starts_local"]
            and views[row.id]["starts_local"].startswith(day)
        ),
        key=lambda row: _agenda_sort_key(views[row.id]),
    )


def _validate_fixed_sequence(before_rows, ordered_rows):
    before = [str(row.id) for row in before_rows if _is_fixed(row)]
    after = [str(row.id) for row in ordered_rows if _is_fixed(row)]
    if before != after:
        raise ValueError("Imported, cancelled, booked, and flight timing stays fixed.")


def _shift_row_to_day(row, target_day, default_timezone):
    if row.starts_at is None or (row.ends_at is not None and row.ends_at <= row.starts_at):
        raise ValueError("Only scheduled plans can move between days.")
    duration = row.ends_at - row.starts_at if row.ends_at is not None else None
    zone = ZoneInfo(row.timezone or default_timezone)
    source_local = row.starts_at.astimezone(zone)
    naive = datetime(
        target_day.year,
        target_day.month,
        target_day.day,
        source_local.hour,
        source_local.minute,
        source_local.second,
        source_local.microsecond,
    )
    first = naive.replace(tzinfo=zone, fold=0)
    second = naive.replace(tzinfo=zone, fold=1)
    if first.utcoffset() != second.utcoffset():
        raise PlanConflict("That local time is ambiguous on the target day.")
    if first.astimezone(UTC).astimezone(zone).replace(tzinfo=None) != naive:
        raise PlanConflict("That local time does not exist on the target day.")
    row.starts_at = first.astimezone(UTC)
    if duration is not None:
        row.ends_at = row.starts_at + duration


def _recalculate_ordered_rows(rows, day, default_timezone):
    """Compact flexible plans in the requested order using saved route estimates."""
    from .sightseeing import travel_minutes

    changed = []
    cursor = None
    previous = None
    for row in rows:
        metadata = row.metadata_json or {}
        status = metadata.get("plan_status", "imported")
        fixed = _is_fixed(row)
        if fixed:
            if cursor and row.starts_at and cursor > row.starts_at:
                raise PlanConflict("The selected order would move through a fixed booking.")
            cursor = row.ends_at or row.starts_at or cursor
            previous = row
            continue
        if status == "cancelled" or not row.starts_at or not row.ends_at:
            previous = row
            continue

        mode = metadata.get("plan_travel_mode")
        mode = mode if mode in {"walking", "transit", "driving", "metro", "bus"} else "walking"
        try:
            travel = int(metadata.get("plan_travel_minutes") or 0)
        except (TypeError, ValueError):
            travel = 0
        source = metadata.get("plan_travel_source")
        if previous and _coordinates(previous) and _coordinates(row):
            travel = travel_minutes(_coordinates(previous), _coordinates(row), mode)
            source = "estimated_" + mode
            metadata = {
                **metadata,
                "plan_travel_minutes": travel,
                "plan_travel_mode": mode,
                "plan_travel_source": source,
            }
        candidate = cursor + timedelta(minutes=max(0, travel)) if cursor else row.starts_at
        end = candidate + (row.ends_at - row.starts_at)
        zone = ZoneInfo(row.timezone or default_timezone)
        if (
            candidate.astimezone(zone).date().isoformat() != day
            or end.astimezone(zone).date().isoformat() != day
        ):
            raise PlanConflict("The selected order does not fit within this day.")
        if candidate != row.starts_at or end != row.ends_at or metadata != row.metadata_json:
            row.starts_at, row.ends_at = candidate, end
            row.metadata_json = metadata
            changed.append(row)
        cursor = end
        previous = row
    return changed


async def reorder_plans(repo, tenant_id, user_id, trip_id, data):
    decision = await authorized_trip(repo, tenant_id, user_id, trip_id, required="edit")
    validate_operation_binding(
        data,
        trip_id=trip_id,
        user_id=user_id,
        access_id=decision["access_id"],
        access_mode=decision["mode"],
    )
    trip = decision["trip"]
    await repo.session.refresh(trip, with_for_update=True)
    rows = list(
        (
            await repo.session.execute(
                select(TripItem)
                .where(TripItem.tenant_id == tenant_id, TripItem.trip_id == trip_id)
                .with_for_update()
            )
        ).scalars()
    )
    views = {row.id: item_view(row, trip.timezone) for row in rows}
    source_day = data.day
    target_day = data.target_day
    move_item_id = data.move_item_id
    if (move_item_id is None) != (target_day is None):
        raise ValueError("A cross-day move needs both move_item_id and target_day.")
    if target_day is not None and target_day == source_day:
        raise ValueError("The target day must differ from the source day.")
    if target_day is not None and not trip.starts_on <= target_day <= trip.ends_on:
        raise ValueError("That date is outside this trip. Select the right trip first.")
    day = source_day.isoformat()
    target_day_value = target_day.isoformat() if target_day else None
    move_item_id_value = str(move_item_id) if move_item_id else None
    ids = [str(item_id) for item_id in data.item_ids]
    request_key = str(data.request_id)
    reorder_audits = (
        await repo.session.execute(
            select(AuditLog)
            .where(
                AuditLog.tenant_id == tenant_id,
                AuditLog.entity_type == "trip",
                AuditLog.entity_id == trip_id,
                AuditLog.event_type == "agent.plan_reordered",
            )
            .order_by(AuditLog.created_at.desc())
        )
    ).scalars()
    for audit in reorder_audits:
        details = audit.details or {}
        if details.get("request_id") != request_key:
            continue
        if any(
            actual != expected
            for actual, expected in (
                (details.get("day"), day),
                (details.get("target_day"), target_day_value),
                (details.get("move_item_id"), move_item_id_value),
                (details.get("item_ids"), ids),
                (details.get("recalculate"), data.recalculate),
            )
        ):
            raise PlanConflict("This reorder request was already used for another itinerary state.")
        result = await agenda(repo, tenant_id, user_id, trip_id)
        result["change"] = _change_from_audit(audit, already_applied=True)
        return result

    source_rows = _rows_for_day(rows, views, source_day)
    if move_item_id is None:
        if len(set(ids)) != len(ids) or set(ids) != {str(row.id) for row in source_rows}:
            raise ValueError("Choose every scheduled stop on the selected day.")
        source_ordered = [
            next(row for row in source_rows if str(row.id) == item_id) for item_id in ids
        ]
        target_rows = source_rows
        target_ordered = source_ordered
    else:
        moved = next((row for row in source_rows if row.id == move_item_id), None)
        if moved is None:
            raise ValueError("The item must be scheduled on the source day.")
        if _is_fixed(moved):
            raise ValueError("Imported, cancelled, booked, and flight timing stays fixed.")
        target_rows = _rows_for_day(rows, views, target_day)
        target_ids = {str(row.id) for row in target_rows}
        if len(set(ids)) != len(ids) or set(ids) != target_ids | {move_item_id_value}:
            raise ValueError(
                "Choose every scheduled stop on the target day, including the moved item."
            )
        source_ordered = [row for row in source_rows if row.id != move_item_id]
        target_by_id = {str(row.id): row for row in target_rows}
        target_ordered = [
            moved if item_id == move_item_id_value else target_by_id[item_id] for item_id in ids
        ]
        _validate_fixed_sequence(source_rows, source_ordered)
        _validate_fixed_sequence(target_rows, target_ordered)

    revision = _revision(rows, trip)
    if data.expected_revision.tzinfo is None or not _same_instant(data.expected_revision, revision):
        raise PlanConflict("This itinerary changed. Refresh it before reordering.")

    affected_before = [(day, source_rows)]
    affected_after = [(day, source_ordered)]
    if target_day is not None:
        affected_before.append((target_day_value, target_rows))
        affected_after.append((target_day_value, target_ordered))
    snapshot = {
        "version": 1,
        "trip_id": str(trip_id),
        "day": day,
        "target_day": target_day_value,
        "days": [
            {"day": affected_day, "items": [_snapshot_row(row) for row in before_rows]}
            for affected_day, before_rows in affected_before
        ],
    }
    if target_day is None:
        snapshot["items"] = [_snapshot_row(row) for row in source_rows]
    if target_day is not None:
        _shift_row_to_day(moved, target_day, trip.timezone)

    now = datetime.now(UTC)
    snapshot_id = uuid4()
    affected_rows = []
    for affected_day, ordered_rows in affected_after:
        for position, row in enumerate(ordered_rows):
            row.metadata_json = {
                **(row.metadata_json or {}),
                "plan_order": position,
                "plan_order_date": affected_day,
                "last_reorder_request_id": request_key,
                "last_reorder_snapshot_id": str(snapshot_id),
            }
            affected_rows.append(row)
    recalculated = []
    if data.recalculate:
        for affected_day, ordered_rows in affected_after:
            recalculated.extend(
                _recalculate_ordered_rows(ordered_rows, affected_day, trip.timezone)
            )
    if data.recalculate or target_day is not None:
        for affected_day, ordered_rows in affected_after:
            _validate_recalculated_rows(ordered_rows, affected_day, trip.timezone)
    for row in affected_rows:
        row.updated_at = now
    after_revision = now.isoformat()
    audit = await repo.create_audit_log(
        tenant_id,
        actor_user_id=user_id,
        event_type="agent.plan_reordered",
        entity_type="trip",
        entity_id=trip_id,
        audit_id=snapshot_id,
        details={
            "trip_id": str(trip_id),
            "day": day,
            "target_day": target_day_value,
            "move_item_id": move_item_id_value,
            "item_ids": ids,
            "request_id": request_key,
            "recalculate": data.recalculate,
            "recalculated_item_ids": [str(row.id) for row in recalculated],
            "snapshot_id": str(snapshot_id),
            "snapshot_version": 1,
            "before_revision": revision.isoformat(),
            "after_revision": after_revision,
            "undoable": True,
            "snapshot": snapshot,
        },
    )
    await repo.session.flush()
    result = await agenda(repo, tenant_id, user_id, trip_id)
    result["change"] = _change_from_audit(audit)
    return result


async def undo_plans(repo, tenant_id, user_id, trip_id, data):
    """Restore a version-bound reorder or replan snapshot without touching fixed timings."""

    decision = await authorized_trip(repo, tenant_id, user_id, trip_id, required="edit")
    validate_operation_binding(
        data,
        trip_id=trip_id,
        user_id=user_id,
        access_id=decision["access_id"],
        access_mode=decision["mode"],
    )
    trip = decision["trip"]
    await repo.session.refresh(trip, with_for_update=True)
    rows = list(
        (
            await repo.session.execute(
                select(TripItem)
                .where(TripItem.tenant_id == tenant_id, TripItem.trip_id == trip_id)
                .with_for_update()
            )
        ).scalars()
    )
    existing_undo = await repo.session.scalar(
        select(AuditLog)
        .where(
            AuditLog.tenant_id == tenant_id,
            AuditLog.entity_type == "trip",
            AuditLog.entity_id == trip_id,
            AuditLog.event_type == "agent.plan_undo",
        )
        .order_by(AuditLog.created_at.desc())
    )
    if existing_undo:
        details = existing_undo.details or {}
        if details.get("request_id") == str(data.request_id):
            if details.get("source_snapshot_id") != str(data.snapshot_id):
                raise PlanConflict("This undo request was already used for another snapshot.")
            result = await agenda(repo, tenant_id, user_id, trip_id)
            result["undo"] = {
                "snapshot_id": str(data.snapshot_id),
                "request_id": str(data.request_id),
                "already_applied": True,
            }
            return result
    source = await repo.session.scalar(
        select(AuditLog).where(
            AuditLog.tenant_id == tenant_id,
            AuditLog.id == data.snapshot_id,
            AuditLog.entity_type == "trip",
            AuditLog.entity_id == trip_id,
            AuditLog.event_type.in_(("agent.plan_reordered", "agent.plan_replanned")),
        )
    )
    if source is None:
        raise TenantScopeError("itinerary snapshot is not in trip scope")
    source_event = source.event_type
    source_details = source.details or {}
    snapshot = source_details.get("snapshot")
    if not isinstance(snapshot, dict) or snapshot.get("version") != 1:
        raise ValueError("This itinerary snapshot cannot be restored.")
    if snapshot.get("trip_id") != str(trip_id):
        raise TenantScopeError("itinerary snapshot is not in trip scope")
    snapshot_days = snapshot.get("days")
    if isinstance(snapshot_days, list):
        expected_days = {source_details.get("day")}
        if source_details.get("target_day"):
            expected_days.add(source_details["target_day"])
        if {
            record.get("day") for record in snapshot_days if isinstance(record, dict)
        } != expected_days:
            raise PlanConflict("The saved itinerary snapshot does not cover both affected days.")
        if any(
            not isinstance(record, dict)
            or not isinstance(record.get("items"), list)
            or not isinstance(record.get("day"), str)
            for record in snapshot_days
        ):
            raise ValueError("This itinerary snapshot has invalid affected days.")
        snapshot_items = [item for record in snapshot_days for item in record["items"]]
    else:
        snapshot_items = snapshot.get("items")
    current_revision = _revision(rows, trip)
    if data.expected_revision.tzinfo is None or not _same_instant(
        data.expected_revision, current_revision
    ):
        raise PlanConflict("This itinerary changed. Refresh it before undoing.")
    try:
        after_revision = datetime.fromisoformat(source_details["after_revision"])
    except (KeyError, TypeError, ValueError) as exc:
        raise PlanConflict("This snapshot is no longer the latest itinerary version.") from exc
    if not _same_instant(after_revision, current_revision):
        raise PlanConflict("This snapshot is no longer the latest itinerary version.")
    empty_addition = snapshot.get("kind") == "recommendation_addition" and bool(
        source_details.get("created_item_ids")
    )
    if not isinstance(snapshot_items, list) or (not snapshot_items and not empty_addition):
        raise ValueError("This itinerary snapshot has no restorable items.")
    current_by_id = {str(row.id): row for row in rows}
    snapshot_ids = [item.get("id") for item in snapshot_items if isinstance(item, dict)]
    if len(snapshot_ids) != len(snapshot_items) or set(snapshot_ids) - set(current_by_id):
        raise PlanConflict("The saved itinerary changed; this snapshot is stale.")
    created_ids = {str(item_id) for item_id in source_details.get("created_item_ids", [])}
    if source_event == "agent.plan_replanned" and any(
        item_id not in current_by_id or _is_fixed(current_by_id[item_id]) for item_id in created_ids
    ):
        raise PlanConflict("A replanned item changed; this snapshot is stale.")
    for item in snapshot_items:
        row = current_by_id[item["id"]]
        if item.get("fixed") is not _is_fixed(row):
            allowed_replan_cancel = (
                source_event == "agent.plan_replanned"
                and item.get("fixed") is False
                and (row.metadata_json or {}).get("plan_status") == "cancelled"
                and (row.metadata_json or {}).get("plan_replaced_by_replan")
                == str(data.snapshot_id)
            )
            if not allowed_replan_cancel:
                raise PlanConflict("A fixed itinerary item changed; this snapshot is stale.")
        if item.get("fixed"):
            current_fixed = {
                "starts_at": row.starts_at.isoformat() if row.starts_at else None,
                "ends_at": row.ends_at.isoformat() if row.ends_at else None,
                "timezone": row.timezone,
            }
            if any(item.get(field) != value for field, value in current_fixed.items()):
                raise PlanConflict("A fixed itinerary item changed; this snapshot is stale.")
    now = datetime.now(UTC)
    restored_ids = []
    snapshot_by_id = {item["id"]: item for item in snapshot_items}
    for row in rows:
        item = snapshot_by_id.get(str(row.id))
        if item is None:
            if source_event == "agent.plan_replanned" and str(row.id) in created_ids:
                row.metadata_json = {
                    **(row.metadata_json or {}),
                    "plan_status": "cancelled",
                    "plan_undo_of": str(data.snapshot_id),
                }
                row.updated_at = now
                restored_ids.append(str(row.id))
            continue
        if item.get("fixed"):
            continue
        row.starts_at = datetime.fromisoformat(item["starts_at"]) if item.get("starts_at") else None
        row.ends_at = datetime.fromisoformat(item["ends_at"]) if item.get("ends_at") else None
        row.timezone = item.get("timezone")
        row.metadata_json = deepcopy(item.get("metadata") or {})
        row.updated_at = now
        restored_ids.append(str(row.id))
    audit = await repo.create_audit_log(
        tenant_id,
        actor_user_id=user_id,
        event_type="agent.plan_undo",
        entity_type="trip",
        entity_id=trip_id,
        details={
            "trip_id": str(trip_id),
            "source_snapshot_id": str(data.snapshot_id),
            "request_id": str(data.request_id),
            "before_revision": current_revision.isoformat(),
            "after_revision": now.isoformat(),
            "restored_item_ids": restored_ids,
            "provenance": {
                "schema": "itinerary-undo-provenance.v1",
                "source": source_event,
                "snapshot_id": str(data.snapshot_id),
            },
        },
    )
    await repo.session.flush()
    result = await agenda(repo, tenant_id, user_id, trip_id)
    result["undo"] = {
        "snapshot_id": str(data.snapshot_id),
        "request_id": str(data.request_id),
        "audit_id": str(audit.id),
        "already_applied": False,
    }
    return result


async def save_plan(
    repo,
    tenant_id,
    user_id,
    trip_id,
    data,
    *,
    item_id=None,
    expected_revision=None,
    source_message_id=None,
    request_id=None,
):
    decision = await authorized_trip(repo, tenant_id, user_id, trip_id, required="edit")
    validate_operation_binding(
        data,
        trip_id=trip_id,
        user_id=user_id,
        access_id=decision["access_id"],
        access_mode=decision["mode"],
    )
    trip = decision["trip"]
    creation_hash = hashlib.sha256(
        json.dumps(data.model_dump(mode="json"), sort_keys=True).encode()
    ).hexdigest()
    creation_id = (
        uuid5(NAMESPACE_URL, f"plan:{tenant_id}:{user_id}:{trip_id}:{request_id}")
        if request_id
        else None
    )
    if item_id is None:
        await repo.session.refresh(trip, with_for_update=True)
    if creation_id:
        existing = await repo.get_trip_item(tenant_id, creation_id)
        if existing:
            if (
                existing.trip_id != trip_id
                or existing.metadata_json.get("creation_hash") != creation_hash
            ):
                raise PlanConflict("This request was already used for a different plan.")
            return item_view(existing, trip.timezone)
    if data.starts_local and not trip.starts_on <= data.starts_local.date() <= trip.ends_on:
        raise ValueError("That date is outside this trip. Select the right trip first.")
    start = (
        data.starts_local.replace(tzinfo=ZoneInfo(data.timezone)).astimezone(UTC)
        if data.starts_local
        else None
    )
    end = (
        start + timedelta(minutes=data.duration_minutes)
        if start and data.duration_minutes
        else None
    )
    if item_id is None and data.status != "cancelled":
        requested_key = _plan_duplicate_key(
            kind=data.kind,
            title=data.title,
            location=data.location,
            place_id=data.place_id,
            starts_at=start,
            ends_at=end,
        )
        existing = next(
            (
                row
                for row in await repo.list_trip_items(tenant_id, trip_id)
                if not _is_hidden_duplicate(row)
                and (row.metadata_json or {}).get("plan_status", "imported") != "cancelled"
                and _row_duplicate_key(row) == requested_key
            ),
            None,
        )
        if existing:
            raise PlanConflict(f"An identical plan is already saved: {existing.title}.")
    if item_id:
        row = (
            await repo.session.execute(
                select(TripItem)
                .where(
                    TripItem.tenant_id == tenant_id,
                    TripItem.trip_id == trip_id,
                    TripItem.id == item_id,
                )
                .with_for_update()
            )
        ).scalar_one_or_none()
        if row is None or not row.metadata_json.get("plan_managed") or _is_hidden_duplicate(row):
            raise TenantScopeError("editable plan not available")
        if request_id and row.metadata_json.get("last_request_id") == str(request_id):
            return item_view(row, trip.timezone)
        if expected_revision is None or row.updated_at != expected_revision:
            raise PlanConflict("This plan changed. Refresh it before saving your edit.")
    else:
        row = await repo.create_trip_item(
            tenant_id,
            trip_id=trip_id,
            kind=TripItemKind(data.kind),
            title=data.title,
            item_id=creation_id,
        )
    previous_day = row.starts_at.date() if item_id and row.starts_at else None
    previous_place_id = (row.metadata_json or {}).get("place_id")
    previous_title, previous_location = row.title, row.location
    canonical_place_id = await _verified_canonical_place_id(repo, tenant_id, user_id, trip_id, data)
    row.kind, row.title, row.location = TripItemKind(data.kind), data.title, data.location
    row.starts_at, row.ends_at, row.timezone = start, end, data.timezone
    row.metadata_json = {
        **row.metadata_json,
        "plan_managed": True,
        "plan_status": data.status,
        "plan_note": data.note,
        "plan_provenance": deepcopy(data.provenance),
        "plan_binding": {
            "trip_id": str(trip_id),
            "actor_user_id": str(user_id),
            "access_id": str(decision["access_id"]) if decision["access_id"] else None,
            "access_mode": decision["mode"],
        },
        **(
            {
                "place_id": data.place_id,
                "latitude": data.latitude,
                "longitude": data.longitude,
            }
            if data.place_id is not None or data.latitude is not None or data.longitude is not None
            else {}
        ),
        **(
            {
                "plan_travel_minutes": data.travel_minutes,
                "plan_travel_mode": data.travel_mode,
                "plan_travel_source": data.travel_source,
            }
            if data.travel_minutes is not None
            else {}
        ),
        **({"creation_hash": creation_hash} if creation_id else {}),
        "source_message_id": str(source_message_id)
        if source_message_id
        else row.metadata_json.get("source_message_id"),
        "last_request_id": str(request_id)
        if request_id
        else row.metadata_json.get("last_request_id"),
    }
    if canonical_place_id:
        row.metadata_json["canonical_place_id"] = canonical_place_id
    elif (
        previous_place_id != data.place_id
        or previous_title != data.title
        or previous_location != data.location
    ):
        row.metadata_json.pop("canonical_place_id", None)
    moved = bool(
        item_id and previous_day and data.starts_local and previous_day != data.starts_local.date()
    )
    if moved:
        row.metadata_json.pop("plan_order", None)
        row.metadata_json.pop("plan_order_date", None)
    row.updated_at = datetime.now(UTC)
    await repo.create_audit_log(
        tenant_id,
        actor_user_id=user_id,
        event_type=(
            "agent.plan_moved" if moved else "agent.plan_updated" if item_id else "agent.plan_added"
        ),
        entity_type="trip_item",
        entity_id=row.id,
        details={
            "trip_id": str(trip_id),
            "status": data.status,
            "change_kind": "moved" if moved else "saved",
            "source_message_id": str(source_message_id) if source_message_id else None,
            "provenance": deepcopy(data.provenance),
        },
    )
    await repo.session.flush()
    return item_view(row, trip.timezone)


async def hide_duplicate_items(
    repo,
    tenant_id,
    user_id,
    trip_id,
    item_ids,
    expected_revision,
    request_id,
):
    decision = await authorized_trip(repo, tenant_id, user_id, trip_id, required="edit")
    trip = decision["trip"]
    if trip.owner_user_id != user_id:
        raise TenantScopeError("only the trip owner can clean up duplicate plans")
    await repo.session.refresh(trip, with_for_update=True)
    rows = list(
        (
            await repo.session.execute(
                select(TripItem)
                .where(TripItem.tenant_id == tenant_id, TripItem.trip_id == trip_id)
                .with_for_update()
            )
        ).scalars()
    )
    revision = _revision(rows, trip)
    if expected_revision.tzinfo is None or not _same_instant(expected_revision, revision):
        raise PlanConflict("This itinerary changed. Refresh it before cleaning up duplicates.")
    candidates = {
        str(row.id): group for group in _duplicate_groups(rows) for row in group["duplicates"]
    }
    requested_ids = {str(item_id) for item_id in item_ids}
    invalid_ids = requested_ids - candidates.keys()
    if invalid_ids:
        raise PlanConflict("Only exact, editable duplicate plans can be hidden.")
    now = datetime.now(UTC)
    kept_by_duplicate = {}
    for item_id in requested_ids:
        row = next(row for row in rows if str(row.id) == item_id)
        group = candidates[item_id]
        keep_id = str(group["keep"].id)
        row.metadata_json = {
            **(row.metadata_json or {}),
            "plan_visibility": "hidden_duplicate",
            "plan_hidden_reason": "duplicate_cleanup",
            "plan_hidden_duplicate_of": keep_id,
            "plan_hidden_at": now.isoformat(),
        }
        row.updated_at = now
        kept_by_duplicate[item_id] = keep_id
    audit = await repo.create_audit_log(
        tenant_id,
        actor_user_id=user_id,
        event_type="itinerary.duplicate_cleanup",
        entity_type="trip",
        entity_id=trip_id,
        details={
            "trip_id": str(trip_id),
            "request_id": str(request_id),
            "hidden_item_ids": sorted(requested_ids),
            "kept_by_duplicate": kept_by_duplicate,
            "provenance": {
                "schema": "itinerary-duplicate-cleanup.v1",
                "operation": "hide_exact_duplicate",
            },
        },
    )
    await repo.session.flush()
    result = await agenda(repo, tenant_id, user_id, trip_id)
    result["duplicate_cleanup"] = {
        "audit_id": str(audit.id),
        "hidden_item_ids": sorted(requested_ids),
        "already_applied": False,
    }
    return result


async def issue_grant(repo, envelope, trip_id):
    from .social import create_access_session

    await owned_trip(repo, envelope.tenant_id, envelope.user_id, trip_id)
    conversation = await repo.find_conversation_by_thread(
        envelope.tenant_id,
        owner_user_id=envelope.user_id,
        provider=envelope.provider,
        channel=envelope.channel,
        external_thread_id=envelope.external_thread_id,
    )
    if conversation is None:
        raise TenantScopeError("conversation not available")
    result = await create_access_session(
        repo, envelope.tenant_id, envelope.user_id, trip_id, mode="edit", expires_in=None
    )
    return f"{conversation.id}.{result['token']}"


async def _legacy_grant_scope(repo, token):
    try:
        conversation_id, secret = token.split(".")
        if len(secret) != 43:
            raise ValueError()
        row = await repo.session.get(Conversation, UUID(conversation_id), with_for_update=True)
        grant = row.metadata_json.get("itinerary_grant") if row else None
        if (
            not grant
            or not secrets.compare_digest(
                grant["hash"], hashlib.sha256(secret.encode()).hexdigest()
            )
            or datetime.fromisoformat(grant["expires_at"]) <= datetime.now(UTC)
        ):
            raise ValueError()
        trip_id = UUID(grant["trip_id"])
        await owned_trip(repo, row.tenant_id, row.owner_user_id, trip_id)
        return row.tenant_id, row.owner_user_id, trip_id
    except (ValueError, TypeError, KeyError) as exc:
        raise TenantScopeError(
            "link expired or not available; request a new one in WhatsApp"
        ) from exc


async def itinerary_scope(repo, token, *, required="view"):
    """Resolve old owner grants and new revocable sessions at one boundary."""

    try:
        scope = await _legacy_grant_scope(repo, token)
        if required == "edit":
            return {"scope": scope, "mode": "owner", "access_id": None, "kind": "grant"}
        return {"scope": scope, "mode": "owner", "access_id": None, "kind": "grant"}
    except TenantScopeError as grant_error:
        from .social import resolve_access_session

        try:
            session = await resolve_access_session(repo, token, required=required)
        except TenantScopeError:
            raise grant_error
        return {**session, "kind": "session"}


async def grant_scope(repo, token):
    """Owner-only scope for callers that also accept durable owner sessions."""
    decision = await itinerary_scope(repo, token)
    if decision["mode"] != "owner":
        raise TenantScopeError("owner access required")
    return decision["scope"]
