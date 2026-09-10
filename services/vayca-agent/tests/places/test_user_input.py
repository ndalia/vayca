from datetime import date
from uuid import uuid4

import pytest
from sqlalchemy import func, select
from tests.integration.test_postgres_persistence import engine, pytestmark  # noqa: F401

from vayca_agent.db.models import DomainEvent, PlaceRecord, Preference
from vayca_agent.db.repositories import Repository, TenantScopeError
from vayca_agent.db.session import create_session_factory
from vayca_agent.places.user_input import (
    InteractionInput,
    ObservationInput,
    TasteInput,
    record_interaction,
    record_observation,
    record_taste,
)


@pytest.mark.asyncio
async def test_user_evidence_is_owned_idempotent_and_durable(engine):  # noqa: F811
    factory = create_session_factory(engine)
    async with factory() as session:
        repo = Repository(session)
        tenant = await repo.create_tenant(f"places-{uuid4()}", "Places test")
        user = await repo.create_user(tenant.id, display_name="Owner")
        other = await repo.create_user(tenant.id, display_name="Other")
        trip = await repo.create_trip(
            tenant.id,
            owner_user_id=user.id,
            name="SF",
            starts_on=date(2026, 9, 10),
            ends_on=date(2026, 9, 10),
        )
        place = PlaceRecord(
            tenant_id=tenant.id,
            canonical_name="Local cafe",
            normalized_name="local cafe",
            primary_category="coffee",
        )
        session.add(place)
        await session.flush()
        data = InteractionInput(idempotency_key="visit-1", place_id=place.id, event_type="visited")
        first = await record_interaction(repo, tenant.id, user.id, trip.id, data)
        assert (await record_interaction(repo, tenant.id, user.id, trip.id, data)).id == first.id
        assert first.payload["visibility"] == "private"
        with pytest.raises(ValueError, match="different interaction"):
            await record_interaction(
                repo, tenant.id, user.id, trip.id, data.model_copy(update={"event_type": "liked"})
            )
        with pytest.raises(TenantScopeError):
            await record_interaction(repo, tenant.id, other.id, trip.id, data)
        taste = TasteInput(
            idempotency_key="onboarding-1", attributes={"coffee": 1, "touristy": -0.7}
        )
        await record_taste(repo, tenant.id, user.id, trip.id, taste)
        await record_taste(repo, tenant.id, user.id, trip.id, taste)
        assert await session.scalar(select(func.count()).select_from(DomainEvent)) == 2
        preference = await session.scalar(select(Preference).where(Preference.user_id == user.id))
        assert preference.value == taste.attributes
        observation = ObservationInput(
            idempotency_key="price-1",
            place_id=place.id,
            fact_type="cost_estimate",
            value={
                "known": True,
                "low_cost": "10",
                "expected_cost": "15",
                "high_cost": "20",
                "currency": "USD",
            },
        )
        observed = await record_observation(repo, tenant.id, user.id, trip.id, observation)
        assert (
            await record_observation(repo, tenant.id, user.id, trip.id, observation)
        ).id == observed.id
        with pytest.raises(ValueError, match="different observation"):
            await record_observation(
                repo,
                tenant.id,
                user.id,
                trip.id,
                observation.model_copy(
                    update={
                        "value": {**observation.value, "expected_cost": "16"},
                    }
                ),
            )
        await session.commit()
    async with factory() as session:
        assert await session.scalar(select(func.count()).select_from(DomainEvent)) == 3
