"""Synthetic SF scenario. Names are illustrative; hours/prices are not live facts."""

import json
from datetime import UTC, datetime, time, timedelta
from decimal import Decimal
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import select
from tests.integration.test_postgres_persistence import engine, pytestmark  # noqa: F401
from tests.places.test_corpus import _release

from vayca_agent.db.models import DomainEvent, PlaceFactRecord
from vayca_agent.db.repositories import Repository, TenantScopeError
from vayca_agent.db.session import create_session_factory
from vayca_agent.places.corpus import FSQParquetCorpus
from vayca_agent.places.engine import generate_day, replan_day
from vayca_agent.places.request import DayRequest, ReplanRequest
from vayca_agent.places.store import PlaceStore
from vayca_agent.places.user_input import (
    InteractionInput,
    TasteInput,
    record_interaction,
    record_taste,
)
from vayca_agent.services.social import _relationship, ensure_user_person


class HoursProvider:
    def __init__(self):
        self.calls = []

    async def enrich(self, request):
        self.calls.append(request)
        return {
            "regularOpeningHours": {
                "periods": [
                    {"open": {"day": day, "hour": 8}, "close": {"day": day, "hour": 23}}
                    for day in range(7)
                ]
            },
            "rating": 5.0,
            "reviews": ["must never be retained"],
        }


@pytest.mark.asyncio
async def test_sf_corpus_to_personalized_day_and_spend_replan(engine, tmp_path):  # noqa: F811
    names = [
        "Touristy Museum",
        "SFMOMA",
        "Sightglass Coffee",
        "Tartine Manufactory",
        "Hayes Valley Design",
        "Neighborhood Art",
        "Quiet Coffee",
    ]
    categories = ["museum", "art", "coffee", "restaurant", "design", "art", "coffee"]
    path = tmp_path / "sf.parquet"
    _release(
        path,
        [
            (
                f"sf-{i}",
                name,
                37.77 + i * 0.001,
                -122.42,
                f"{i} Test St",
                "San Francisco",
                [categories[i]],
                None,
                None,
                None,
            )
            for i, name in enumerate(names)
        ],
    )
    corpus = FSQParquetCorpus(path, release_id="synthetic-test-release")
    zone = ZoneInfo("America/Los_Angeles")
    day = datetime.now(zone).date() + timedelta(days=1)
    request = DayRequest(
        day=day,
        start_at=datetime.combine(day, time(9), zone),
        end_at=datetime.combine(day, time(22), zone),
        timezone="America/Los_Angeles",
        latitude=37.77,
        longitude=-122.42,
        radius_m=3000,
        budget={"currency": "USD", "hard_limit": "175"},
        max_stops=6,
        dietary_requirements=["vegetarian"],
    )
    factory = create_session_factory(engine)
    async with factory() as session:
        repo = Repository(session)
        tenant = await repo.create_tenant(f"sf-{uuid4()}", "SF demo")
        user = await repo.create_user(tenant.id, display_name="Traveler")
        friend = await repo.create_user(tenant.id, display_name="Friend")
        outsider = await repo.create_user(tenant.id, display_name="Private stranger")
        trip = await repo.create_trip(
            tenant.id, owner_user_id=user.id, name="SF", starts_on=day, ends_on=day
        )
        friend_trip = await repo.create_trip(
            tenant.id, owner_user_id=friend.id, name="SF friend", starts_on=day, ends_on=day
        )
        store = PlaceStore(repo)
        # Missing facts prevent selection, but cold retrieval/materialization still runs.
        discovery = await generate_day(repo, tenant.id, user.id, trip.id, request, corpus=corpus)
        assert discovery["telemetry"]["cold_corpus_candidates"] == 7
        assert discovery["telemetry"]["places_materialized"] == 7
        assert not discovery["itinerary"]["visits"]
        rows = await store.query_radius(tenant.id, 37.77, -122.42, 3000)
        ids = {row.canonical_name: row.id for row in rows}
        observed = datetime.now(UTC)
        hours = {
            "timezone": "America/Los_Angeles",
            "regular_hours": {
                str(day): [{"open_minute": 480, "close_minute": 1380}] for day in range(7)
            },
            "confidence": 0.95,
        }
        for index, name in enumerate(names):
            place_id = ids[name]
            values = {
                "cost_estimate": {
                    "known": True,
                    "low_cost": "30",
                    "expected_cost": "35",
                    "high_cost": "35",
                    "currency": "USD",
                    "confidence": "0.9",
                    "source": "vayca",
                },
                "expected_duration": {"minutes": 90 if index in (1, 4, 5) else 45},
                "dietary": {"vegetarian": True},
                "rating": 4.9 if index == 0 else 4.3,
                "review_count": 100,
            }
            if index != 0:
                values["opening_hours"] = hours
            for kind, value in values.items():
                await store.record_fact(
                    tenant.id,
                    place_id,
                    fact_type=kind,
                    value=value,
                    source="vayca",
                    confidence=0.95,
                    observed_at=observed,
                    freshness_expires_at=observed + timedelta(days=7),
                )
        await store.attach_external_identity(
            tenant.id,
            ids[names[0]],
            provider="google_places",
            provider_place_id="synthetic-google-id",
        )
        await record_taste(
            repo,
            tenant.id,
            user.id,
            trip.id,
            TasteInput(
                idempotency_key="onboard", attributes={"coffee": 0.2, "art": 0.2, "design": 0.2}
            ),
        )
        provider = HoursProvider()
        cold_start = await generate_day(
            repo, tenant.id, user.id, trip.id, request, provider=provider
        )
        assert cold_start["itinerary"]["validation"]["valid"]
        assert len(cold_start["itinerary"]["visits"]) >= 3
        assert Decimal(cold_start["itinerary"]["validation"]["conservative_spend"]) <= 175
        assert len(provider.calls) == 1
        assert provider.calls[0].fields == ["regularOpeningHours"]
        assert cold_start["telemetry"]["candidate_count_before_external_enrichment"] == 7
        # Replace request-only hours with an independently obtained Vayca observation.
        await store.record_fact(
            tenant.id,
            ids[names[0]],
            fact_type="opening_hours",
            value=hours,
            source="vayca",
            confidence=0.95,
            observed_at=observed,
            freshness_expires_at=observed + timedelta(days=7),
        )
        me = await ensure_user_person(repo, tenant.id, user.id)
        peer = await ensure_user_person(repo, tenant.id, friend.id)
        await _relationship(
            repo,
            tenant.id,
            me.graph_entity_id,
            peer.graph_entity_id,
            "FRIEND_OF",
            created_by_user_id=user.id,
        )
        similarity = await _relationship(
            repo,
            tenant.id,
            me.graph_entity_id,
            peer.graph_entity_id,
            "SIMILAR_TASTE",
            created_by_user_id=user.id,
        )
        similarity.strength = Decimal(".92")
        for index, (name, kind) in enumerate(
            [
                (names[0], "replanned_away"),
                (names[0], "disliked"),
                (names[1], "liked"),
                (names[2], "liked"),
                (names[4], "itinerary_retained"),
            ]
        ):
            await record_interaction(
                repo,
                tenant.id,
                user.id,
                trip.id,
                InteractionInput(
                    idempotency_key=f"history-{index}", place_id=ids[name], event_type=kind
                ),
            )
        await record_interaction(
            repo,
            tenant.id,
            friend.id,
            friend_trip.id,
            InteractionInput(
                idempotency_key="friend-like",
                place_id=ids[names[5]],
                event_type="liked",
                share_with_friends=True,
            ),
        )
        # Private stranger feedback cannot enter ranking.
        session.add(
            DomainEvent(
                tenant_id=tenant.id,
                actor_user_id=outsider.id,
                aggregate_type="place",
                aggregate_id=ids[names[0]],
                event_type="places.interaction",
                payload={"event_type": "liked", "visibility": "private"},
            )
        )
        await session.flush()
        learned = await generate_day(repo, tenant.id, user.id, trip.id, request, provider=provider)
        before = [row["place_id"] for row in cold_start["ranked"]]
        after = [row["place_id"] for row in learned["ranked"]]
        assert before != after
        assert after.index(str(ids[names[0]])) > before.index(str(ids[names[0]]))
        assert learned["itinerary"]["validation"]["valid"]
        assert learned["telemetry"]["external_enrichment_calls"] == 0
        assert any(
            c["name"] == "friend_affinity"
            for row in learned["ranked"]
            for c in row["contributions"]
        )
        assert any(
            c["name"] == "similar_taste_affinity"
            for row in learned["ranked"]
            for c in row["contributions"]
        )
        repair_request = ReplanRequest(
            plan_id=UUID(learned["plan_id"]),
            now=datetime.combine(day, time(12), zone),
            unexpected_spend="25",
            tired=True,
            idempotency_key="lunch-overrun",
        )
        repaired = await replan_day(repo, tenant.id, user.id, trip.id, repair_request)
        assert repaired["itinerary"]["validation"]["valid"]
        assert repaired["telemetry"]["external_enrichment_calls"] == 0
        assert Decimal(repaired["itinerary"]["validation"]["conservative_spend"]) <= 175
        assert len(provider.calls) == 1
        assert (await replan_day(repo, tenant.id, user.id, trip.id, repair_request)) == repaired
        with pytest.raises(TenantScopeError):
            await replan_day(repo, tenant.id, outsider.id, trip.id, repair_request)
        snapshots = (
            await session.scalars(
                select(DomainEvent).where(DomainEvent.event_type == "places.plan_generated")
            )
        ).all()
        assert all(
            all("hours" not in visit for visit in row.payload["visits"])
            and "must never be retained" not in str(row.payload)
            for row in snapshots
        )
        facts = (await session.scalars(select(PlaceFactRecord))).all()
        assert all("google" not in row.source for row in facts)
        print(
            json.dumps(
                {
                    "cold_start_order": [row["name"] for row in cold_start["ranked"]],
                    "personalized_order": [row["name"] for row in learned["ranked"]],
                    "budget": "175 USD",
                    "unexpected_spend": "25 USD",
                    "replan_conservative_spend": repaired["itinerary"]["validation"][
                        "conservative_spend"
                    ],
                    "enrichment_fields": provider.calls[0].fields,
                    "enrichment_calls": len(provider.calls),
                    "replan_external_calls": 0,
                },
                indent=2,
            )
        )
        await session.commit()
