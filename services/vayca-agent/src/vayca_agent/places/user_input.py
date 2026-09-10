"""Authorized, idempotent user evidence; derived preferences can be rebuilt."""

import json
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

from pydantic import AwareDatetime, Field, field_validator
from sqlalchemy import select

from vayca_agent.db.models import DomainEvent, PlaceFactRecord, PlaceRecord, Preference, User
from vayca_agent.db.repositories import Repository, TenantScopeError
from vayca_agent.domain.base import DomainModel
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


async def record_interaction(
    repo: Repository,
    tenant_id: UUID,
    user_id: UUID,
    trip_id: UUID,
    data: InteractionInput,
) -> DomainEvent:
    await owned_trip(repo, tenant_id, user_id, trip_id)
    if data.event_type not in INTERACTIONS:
        raise ValueError("unsupported place interaction")
    if data.occurred_at > datetime.now(UTC):
        raise ValueError("interaction cannot occur in the future")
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
