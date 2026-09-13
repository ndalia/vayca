"""Owned trip plans and short-lived editor grants on existing canonical records."""

import hashlib
import json
import secrets
from datetime import UTC, date, datetime, timedelta
from typing import Literal
from uuid import NAMESPACE_URL, UUID, uuid5
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from sqlalchemy import select

from vayca_agent.db.models import Conversation, TripItem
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


class PlanConflict(ValueError):
    pass


async def owned_trip(repo, tenant_id, user_id, trip_id):
    trip = await repo.get_trip(tenant_id, trip_id)
    if trip is None or trip.owner_user_id != user_id:
        raise TenantScopeError("trip not available")
    return trip


async def authorized_trip(repo, tenant_id, user_id, trip_id, *, required="view"):
    from .social import trip_access

    return await trip_access(repo, tenant_id, user_id, trip_id, required=required)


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
        "plan_order": plan_order,
        "revision": row.updated_at.isoformat(),
        "editable": metadata.get("plan_managed") is True,
    }


async def agenda(repo, tenant_id, user_id, trip_id):
    decision = await authorized_trip(repo, tenant_id, user_id, trip_id)
    trip = decision["trip"]
    owner = await repo.get_user(tenant_id, trip.owner_user_id)
    rows = await repo.list_trip_items(tenant_id, trip_id)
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
            warnings.append(f"Overlap: {left['title']} and {right['title']}")
    return {
        "trip": {
            "id": str(trip.id),
            "name": trip.name,
            "destination": trip.destination,
            "starts_on": trip.starts_on.isoformat(),
            "ends_on": trip.ends_on.isoformat(),
            "timezone": trip.timezone,
            "access_mode": decision["mode"],
            "owner_label": owner.display_name if decision["mode"] != "owner" and owner else None,
            "actor_user_id": str(user_id),
            "access_id": str(decision["access_id"]) if decision["access_id"] else None,
            "revision": max((row.updated_at for row in rows), default=trip.updated_at).isoformat(),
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


def _recalculate_ordered_rows(rows, day, default_timezone):
    """Compact flexible plans in the requested order using saved route estimates."""
    from .sightseeing import travel_minutes

    changed = []
    cursor = None
    previous = None
    for row in rows:
        metadata = row.metadata_json or {}
        status = metadata.get("plan_status", "imported")
        managed = metadata.get("plan_managed") is True
        fixed = not managed or row.kind == TripItemKind.FLIGHT or status == "booked"
        if fixed:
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
        if candidate.astimezone(zone).date().isoformat() != day:
            previous = row
            continue
        if candidate != row.starts_at or end != row.ends_at or metadata != row.metadata_json:
            row.starts_at, row.ends_at = candidate, end
            row.metadata_json = metadata
            changed.append(row)
        cursor = end
        previous = row
    return changed


async def reorder_plans(repo, tenant_id, user_id, trip_id, data):
    trip = (await authorized_trip(repo, tenant_id, user_id, trip_id, required="edit"))["trip"]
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
    day = data.day.isoformat()
    day_rows = [
        row
        for row in rows
        if views[row.id]["starts_local"] and views[row.id]["starts_local"].startswith(day)
    ]
    ids = [str(item_id) for item_id in data.item_ids]
    if len(set(ids)) != len(ids) or set(ids) != {str(row.id) for row in day_rows}:
        raise ValueError("Choose every scheduled stop on the selected day.")
    request_key = str(data.request_id)
    if day_rows and all(
        (row.metadata_json or {}).get("last_reorder_request_id") == request_key for row in day_rows
    ):
        return await agenda(repo, tenant_id, user_id, trip_id)
    revision = max((row.updated_at for row in rows), default=trip.updated_at)
    if data.expected_revision.tzinfo is None or data.expected_revision != revision:
        raise PlanConflict("This itinerary changed. Refresh it before reordering.")
    ordered = [next(row for row in day_rows if str(row.id) == item_id) for item_id in ids]
    now = datetime.now(UTC)
    for position, row in enumerate(ordered):
        row.metadata_json = {
            **(row.metadata_json or {}),
            "plan_order": position,
            "plan_order_date": day,
            "last_reorder_request_id": request_key,
        }
        row.updated_at = now
    recalculated = (
        _recalculate_ordered_rows(ordered, day, trip.timezone) if data.recalculate else []
    )
    for row in recalculated:
        row.updated_at = now
    await repo.create_audit_log(
        tenant_id,
        actor_user_id=user_id,
        event_type="agent.plan_reordered",
        entity_type="trip",
        entity_id=trip_id,
        details={
            "trip_id": str(trip_id),
            "day": day,
            "item_ids": ids,
            "recalculate": data.recalculate,
            "recalculated_item_ids": [str(row.id) for row in recalculated],
        },
    )
    await repo.session.flush()
    return await agenda(repo, tenant_id, user_id, trip_id)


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
    trip = (await authorized_trip(repo, tenant_id, user_id, trip_id, required="edit"))["trip"]
    creation_hash = hashlib.sha256(
        json.dumps(data.model_dump(mode="json"), sort_keys=True).encode()
    ).hexdigest()
    creation_id = (
        uuid5(NAMESPACE_URL, f"plan:{tenant_id}:{user_id}:{trip_id}:{request_id}")
        if request_id
        else None
    )
    if creation_id:
        await repo.session.refresh(trip, with_for_update=True)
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
        if row is None or not row.metadata_json.get("plan_managed"):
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
    row.kind, row.title, row.location = TripItemKind(data.kind), data.title, data.location
    row.starts_at, row.ends_at, row.timezone = start, end, data.timezone
    row.metadata_json = {
        **row.metadata_json,
        "plan_managed": True,
        "plan_status": data.status,
        "plan_note": data.note,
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
        },
    )
    await repo.session.flush()
    return item_view(row, trip.timezone)


async def issue_grant(repo, envelope, trip_id):
    await owned_trip(repo, envelope.tenant_id, envelope.user_id, trip_id)
    conversation = await repo.find_conversation_by_thread(
        envelope.tenant_id,
        owner_user_id=envelope.user_id,
        provider=envelope.provider,
        channel=envelope.channel,
        external_thread_id=envelope.external_thread_id,
    )
    if conversation is None or conversation.owner_user_id != envelope.user_id:
        raise TenantScopeError("conversation not available")
    # Keep changes made by the caller in this transaction before refreshing the grant row.
    await repo.session.flush()
    await repo.session.refresh(conversation, with_for_update=True)
    secret = secrets.token_urlsafe(32)
    conversation.metadata_json = {
        **conversation.metadata_json,
        "itinerary_grant": {
            "hash": hashlib.sha256(secret.encode()).hexdigest(),
            "trip_id": str(trip_id),
            "expires_at": (datetime.now(UTC) + timedelta(hours=2)).isoformat(),
        },
    }
    return f"{conversation.id}.{secret}"


async def grant_scope(repo, token):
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
        scope = await grant_scope(repo, token)
        if required == "edit":
            return {"scope": scope, "mode": "owner", "kind": "grant"}
        return {"scope": scope, "mode": "owner", "kind": "grant"}
    except TenantScopeError as grant_error:
        from .social import resolve_access_session

        try:
            session = await resolve_access_session(repo, token, required=required)
        except TenantScopeError:
            raise grant_error
        return {**session, "kind": "session"}
