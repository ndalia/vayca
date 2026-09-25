"""Authorized, idempotent user evidence; derived preferences can be rebuilt."""

import json
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

from pydantic import AwareDatetime, Field, field_validator
from sqlalchemy import select

from vayca_agent.db.models import (
    DomainEvent,
    PlaceFactRecord,
    PlaceRecord,
    Preference,
    TripItem,
    User,
)
from vayca_agent.db.repositories import Repository, TenantScopeError
from vayca_agent.domain.base import DomainModel
from vayca_agent.domain.enums import TripStatus
from vayca_agent.services.plans import owned_trip

INTERACTIONS = frozenset(
    "viewed candidate_retrieved candidate_ranked recommended recommendation_shown "
    "recommendation_opened accepted rejected saved shared itinerary_added itinerary_removed "
    "itinerary_retained visited skipped replanned_away liked disliked posted rated "
    "recommended_to_friend friend_used_recommendation recommendation_ignored "
    "recommendation_rejected visited_but_disliked friend_recommendation_ignored".split()
)


class InteractionInput(DomainModel):
    idempotency_key: str = Field(min_length=1, max_length=100)
    place_id: UUID
    event_type: str = Field(min_length=1, max_length=60)
    occurred_at: AwareDatetime = Field(default_factory=lambda: datetime.now(UTC))
    context: dict = Field(default_factory=dict, max_length=30)
    share_with_friends: bool = False

    @field_validator("context")
    @classmethod
    def bounded_context(cls, value: dict[str, Any]) -> dict[str, Any]:
        if len(json.dumps(value, allow_nan=False).encode()) > 16_384:
            raise ValueError("interaction context exceeds 16 KiB")
        return value


class TasteInput(DomainModel):
    idempotency_key: str = Field(min_length=1, max_length=100)
    attributes: dict[str, float] = Field(min_length=1, max_length=50)


async def authorized_place(
    repo: Repository, tenant_id: UUID, user_id: UUID, place_id: UUID
) -> PlaceRecord:
    place = await repo.session.scalar(
        select(PlaceRecord).where(PlaceRecord.id == place_id, PlaceRecord.tenant_id == tenant_id)
    )
    origins = (
        await repo.session.scalars(
            select(PlaceFactRecord).where(
                PlaceFactRecord.tenant_id == tenant_id,
                PlaceFactRecord.place_id == place_id,
                PlaceFactRecord.fact_type == "place_origin",
                PlaceFactRecord.source == "vayca_user",
            )
        )
    ).all()
    if place is None or any(
        fact.provenance_json.get("actor_user_id") != str(user_id) for fact in origins
    ):
        raise TenantScopeError("place is not available")
    return place


async def _trip_item_places(repo: Repository, tenant_id: UUID, items: list[TripItem]):
    references = {
        item.id: str(
            (item.metadata_json or {}).get("canonical_place_id")
            or (item.metadata_json or {}).get("place_id")
            or ""
        ).strip()
        for item in items
        if item.kind.value != "flight"
        and (item.metadata_json or {}).get("plan_status", "imported") != "cancelled"
    }
    if not references:
        return {}
    # ponytail: only exact PlaceRecord UUIDs match; provider IDs need provider-scoped joins.
    place_ids = set()
    for value in references.values():
        try:
            place_ids.add(UUID(value))
        except (TypeError, ValueError):
            continue
    if not place_ids:
        return {}
    places = {
        place.id: place
        for place in (
            await repo.session.scalars(
                select(PlaceRecord).where(
                    PlaceRecord.tenant_id == tenant_id, PlaceRecord.id.in_(place_ids)
                )
            )
        ).all()
    }
    result = {}
    for item_id, value in references.items():
        try:
            place_id = UUID(value)
        except (TypeError, ValueError):
            continue
        if place_id in places:
            result[item_id] = places[place_id]
    return result


async def itinerary_place_for_item(
    repo: Repository,
    tenant_id: UUID,
    user_id: UUID,
    trip_id: UUID,
    item_id: UUID,
    *,
    for_memory: bool = False,
) -> PlaceRecord | None:
    await owned_trip(repo, tenant_id, user_id, trip_id)
    item = await repo.session.scalar(
        select(TripItem).where(
            TripItem.tenant_id == tenant_id,
            TripItem.trip_id == trip_id,
            TripItem.id == item_id,
        )
    )
    if item is None:
        raise TenantScopeError("itinerary item is not available")
    if for_memory:
        metadata = item.metadata_json or {}
        status = metadata.get("plan_status", "imported")
        if (
            item.kind.value == "flight"
            or status in {"cancelled", "idea"}
            or metadata.get("plan_visibility") == "hidden_duplicate"
            or not item.starts_at
        ):
            raise ValueError("Only dated place stops can be saved as trip memories.")
        if item.starts_at > datetime.now(UTC):
            raise ValueError("Future itinerary stops cannot be saved as trip memories.")
    return (await _trip_item_places(repo, tenant_id, [item])).get(item.id)


async def itinerary_memory_candidates(
    repo: Repository, tenant_id: UUID, user_id: UUID, trip_id: UUID
):
    await owned_trip(repo, tenant_id, user_id, trip_id)
    items = list(
        (
            await repo.session.scalars(
                select(TripItem)
                .where(TripItem.tenant_id == tenant_id, TripItem.trip_id == trip_id)
                .order_by(TripItem.starts_at, TripItem.created_at)
            )
        ).all()
    )
    now = datetime.now(UTC)
    items = [
        item
        for item in items
        if item.kind.value != "flight"
        and (item.metadata_json or {}).get("plan_status", "imported") not in {"cancelled", "idea"}
        and (item.metadata_json or {}).get("plan_visibility") != "hidden_duplicate"
        and item.starts_at is not None
        and item.starts_at <= now
    ]
    places = await _trip_item_places(repo, tenant_id, items)
    return [
        {"item_id": str(item.id), "title": item.title, "location": item.location or ""}
        for item in items
        if item.id in places
    ]


async def record_interaction(
    repo: Repository,
    tenant_id: UUID,
    user_id: UUID,
    trip_id: UUID,
    data: InteractionInput,
) -> DomainEvent:
    trip = await owned_trip(repo, tenant_id, user_id, trip_id)
    if data.event_type not in INTERACTIONS:
        raise ValueError("unsupported place interaction")
    if data.occurred_at > datetime.now(UTC):
        raise ValueError("interaction cannot occur in the future")
    feedback = data.context.get("source") == "post_trip_feedback"
    if feedback and (
        trip.status != TripStatus.COMPLETED
        or data.event_type not in {"visited", "liked", "skipped"}
        or data.context.get("trip_item_id") is None
        or (data.share_with_friends and data.event_type != "visited")
    ):
        raise ValueError("post-trip feedback must match a completed trip stop")
    item_id = data.context.get("trip_item_id")
    if item_id is not None:
        try:
            place = await itinerary_place_for_item(
                repo,
                tenant_id,
                user_id,
                trip_id,
                UUID(str(item_id)),
                for_memory=feedback,
            )
        except ValueError as exc:
            raise ValueError("interaction has an invalid itinerary item") from exc
        if place is None or place.id != data.place_id:
            raise TenantScopeError("place is not available for this itinerary item")
        await authorized_place(repo, tenant_id, user_id, place.id)
    else:
        place = await authorized_place(repo, tenant_id, user_id, data.place_id)
    payload = {
        "trip_id": str(trip_id),
        "event_type": data.event_type,
        "occurred_at": data.occurred_at.isoformat(),
        "context": data.context,
        "visibility": "friends" if data.share_with_friends else "private",
    }
    row, created = await repo._insert_idempotent(
        DomainEvent,
        {
            "id": uuid4(),
            "tenant_id": tenant_id,
            "actor_user_id": user_id,
            "aggregate_type": "place",
            "aggregate_id": place.id,
            "event_type": "places.interaction",
            "payload": payload,
            "idempotency_key": f"places:{user_id}:{data.idempotency_key}",
            "processing_status": "completed",
        },
        ("tenant_id", "idempotency_key"),
    )
    if not created and (
        row.aggregate_id != place.id
        or row.payload.get("trip_id") != str(trip_id)
        or row.payload.get("event_type") != data.event_type
        or row.payload.get("context") != data.context
        or row.payload.get("visibility") != payload["visibility"]
    ):
        raise ValueError("idempotency key was already used for a different interaction")
    return row


async def record_taste(
    repo: Repository,
    tenant_id: UUID,
    user_id: UUID,
    trip_id: UUID,
    data: TasteInput,
) -> DomainEvent:
    await owned_trip(repo, tenant_id, user_id, trip_id)
    await repo.session.scalar(
        select(User).where(User.tenant_id == tenant_id, User.id == user_id).with_for_update()
    )
    if any(
        not key.strip() or len(key) > 80 or not -1 <= value <= 1
        for key, value in data.attributes.items()
    ):
        raise ValueError("taste attributes require names and finite values between -1 and 1")
    event, created = await repo._insert_idempotent(
        DomainEvent,
        {
            "id": uuid4(),
            "tenant_id": tenant_id,
            "actor_user_id": user_id,
            "aggregate_type": "user",
            "aggregate_id": user_id,
            "event_type": "places.preference_observed",
            "payload": {"trip_id": str(trip_id), "attributes": data.attributes},
            "idempotency_key": f"places-taste:{user_id}:{data.idempotency_key}",
            "processing_status": "completed",
        },
        ("tenant_id", "idempotency_key"),
    )
    if not created:
        if event.payload != {"trip_id": str(trip_id), "attributes": data.attributes}:
            raise ValueError("idempotency key was already used for different preferences")
        return event
    preference = await repo.session.scalar(
        select(Preference)
        .where(
            Preference.tenant_id == tenant_id,
            Preference.user_id == user_id,
            Preference.preference_key == "places.taste",
        )
        .with_for_update()
    )
    if preference is None:
        preference = Preference(
            tenant_id=tenant_id, user_id=user_id, preference_key="places.taste", value={}
        )
        repo.session.add(preference)
    preference.value = {**preference.value, **data.attributes}
    preference.source = "explicit_user"
    await repo.session.flush()
    return event


class UserPlaceInput(DomainModel):
    name: str = Field(min_length=1, max_length=300)
    latitude: float = Field(ge=-90, le=90, allow_inf_nan=False)
    longitude: float = Field(ge=-180, le=180, allow_inf_nan=False)
    category: str = Field(default="user_place", min_length=1, max_length=100)
    address: str | None = Field(default=None, max_length=500)
    city: str | None = Field(default=None, max_length=200)


class ObservationInput(DomainModel):
    idempotency_key: str = Field(min_length=1, max_length=100)
    place_id: UUID
    fact_type: str = Field(min_length=1, max_length=80)
    value: dict = Field(max_length=30)
    observed_at: AwareDatetime = Field(default_factory=lambda: datetime.now(UTC))


async def record_observation(
    repo: Repository,
    tenant_id: UUID,
    user_id: UUID,
    trip_id: UUID,
    data: ObservationInput,
) -> DomainEvent:
    from datetime import timedelta

    from .constraints import CostEstimate, OpeningHours
    from .store import PlaceStore

    await owned_trip(repo, tenant_id, user_id, trip_id)
    if data.observed_at > datetime.now(UTC):
        raise ValueError("observation cannot occur in the future")
    if data.fact_type == "opening_hours":
        value = (
            OpeningHours.model_validate(data.value)
            .model_copy(
                update={
                    "source": "vayca_user",
                    "confidence": 0.7,
                    "last_verified_at": data.observed_at,
                    "freshness_expires_at": data.observed_at + timedelta(days=7),
                }
            )
            .model_dump(mode="json")
        )
    elif data.fact_type == "cost_estimate":
        value = (
            CostEstimate.model_validate(data.value)
            .model_copy(
                update={
                    "source": "vayca_user",
                    "confidence": Decimal("0.7"),
                }
            )
            .model_dump(mode="json")
        )
    elif data.fact_type == "expected_duration":
        minutes = data.value.get("minutes")
        if not isinstance(minutes, int) or isinstance(minutes, bool) or not 1 <= minutes <= 1440:
            raise ValueError("duration requires minutes between 1 and 1440")
        value = {"minutes": minutes}
    elif data.fact_type == "dietary":
        if set(data.value) != {"vegetarian"} or not isinstance(data.value["vegetarian"], bool):
            raise ValueError("dietary observation requires vegetarian true or false")
        value = data.value
    else:
        raise ValueError("unsupported user observation type")
    place = await authorized_place(repo, tenant_id, user_id, data.place_id)
    payload = {
        "trip_id": str(trip_id),
        "fact_type": data.fact_type,
        "value": value,
        "submitted_value": data.value,
    }
    event, created = await repo._insert_idempotent(
        DomainEvent,
        {
            "id": uuid4(),
            "tenant_id": tenant_id,
            "actor_user_id": user_id,
            "aggregate_type": "place",
            "aggregate_id": place.id,
            "event_type": "places.user_observation",
            "payload": payload,
            "idempotency_key": f"places-fact:{user_id}:{data.idempotency_key}",
            "processing_status": "completed",
        },
        ("tenant_id", "idempotency_key"),
    )
    if not created:
        if (
            event.aggregate_id != place.id
            or event.payload["fact_type"] != data.fact_type
            or event.payload["trip_id"] != str(trip_id)
            or event.payload["submitted_value"] != data.value
        ):
            raise ValueError("idempotency key was already used for a different observation")
        return event
    await PlaceStore(repo).record_fact(
        tenant_id,
        place.id,
        fact_type=data.fact_type,
        value=value,
        source="vayca_user",
        observed_at=data.observed_at,
        confidence=0.7,
        freshness_expires_at=data.observed_at + timedelta(days=7),
        provenance={
            "user_id": str(user_id),
            "trip_id": str(trip_id),
            "visibility": "private",
            "event_id": str(event.id),
        },
        provider_policy={"retain_raw_value": True},
    )
    return event
