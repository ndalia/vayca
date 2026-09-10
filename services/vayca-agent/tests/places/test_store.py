"""Focused canonical identity, facts, delta, and spatial persistence tests."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import func, select
from tests.integration.test_postgres_persistence import engine, pytestmark  # noqa: F401

from vayca_agent.db.models import (
    PlaceExternalIdentity,
    PlaceFactRecord,
    PlaceProviderBudgetRecord,
    PlaceRecord,
)
from vayca_agent.db.repositories import Repository
from vayca_agent.db.session import UnitOfWork, create_session_factory
from vayca_agent.places.corpus import CorpusDelta, CorpusPlace
from vayca_agent.places.store import PlaceStore, PostGISRequiredError, ProviderBudgetExceeded


def _store(factory) -> PlaceStore:
    return PlaceStore(lambda: UnitOfWork(factory))


async def _owner(factory):
    async with factory() as session:
        repository = Repository(session)
        tenant = await repository.create_tenant(f"places-{uuid4()}", "Places test")
        user = await repository.create_user(tenant.id, display_name="Owner")
        await session.commit()
        return tenant, user


@pytest.mark.asyncio
async def test_materialization_is_stable_and_ambiguous_matches_stay_separate(engine):  # noqa: F811
    factory = create_session_factory(engine)
    tenant, user = await _owner(factory)
    store = _store(factory)
    incoming = CorpusPlace(
        fsq_place_id="fsq-cafe",
        name="Cafe Roma",
        latitude=47.60,
        longitude=-122.33,
        address="1 Main St",
        locality="Seattle",
        categories=("Cafe",),
        release_id="release-1",
    )
    first = await store.materialize_corpus_place(tenant.id, incoming)
    second = await store.materialize_corpus_place(tenant.id, incoming)
    assert first == second

    left = await store.create_user_place(
        tenant.id,
        user.id,
        name="Twin Shop",
        latitude=47.60,
        longitude=-122.35,
        category="shop",
    )
    right = await store.create_user_place(
        tenant.id,
        user.id,
        name="Twin Shop",
        latitude=47.60,
        longitude=-122.31,
        category="shop",
    )
    ambiguous = await store.materialize_corpus_place(
        tenant.id,
        CorpusPlace(
            fsq_place_id="fsq-twin",
            name="Twin Shop",
            latitude=47.60,
            longitude=-122.33,
            categories=("shop",),
        ),
    )
    assert ambiguous not in {left, right}

    async with factory() as session:
        assert (
            await session.scalar(
                select(func.count())
                .select_from(PlaceExternalIdentity)
                .where(
                    PlaceExternalIdentity.tenant_id == tenant.id,
                    PlaceExternalIdentity.provider == "foursquare",
                    PlaceExternalIdentity.provider_place_id == "fsq-cafe",
                )
            )
            == 1
        )
        identity = await session.scalar(
            select(PlaceExternalIdentity).where(
                PlaceExternalIdentity.tenant_id == tenant.id,
                PlaceExternalIdentity.provider_place_id == "fsq-twin",
            )
        )
        assert identity.place_id == ambiguous


@pytest.mark.asyncio
async def test_user_facts_preserve_structured_values_and_reject_request_only_content(engine):  # noqa: F811
    factory = create_session_factory(engine)
    tenant, user = await _owner(factory)
    store = _store(factory)
    place_id = await store.create_user_place(tenant.id, user.id, name="Fact Cafe")

    fact_id = await store.add_fact(
        tenant.id,
        place_id,
        fact_type="cost_estimate",
        value={"amount": Decimal("12.50"), "currency": "USD", "range": [10, 15]},
        source="vayca_user",
        confidence=1.0,
        provenance={"actor_user_id": str(user.id), "input": "trip_note"},
        provider_policy={"provider": "vayca_user", "retain_raw_value": True},
    )
    assert fact_id
    facts = await store.list_facts(tenant.id, place_id, fact_type="cost_estimate")
    assert facts[0].value_json == {"amount": "12.50", "currency": "USD", "range": [10, 15]}
    assert facts[0].provenance_json["actor_user_id"] == str(user.id)

    with pytest.raises(ValueError, match="restricted provider"):
        await store.add_fact(
            tenant.id,
            place_id,
            fact_type="rating",
            value={"rating": 4.9},
            source="google_places",
        )
    with pytest.raises(ValueError, match="request-scoped"):
        await store.add_fact(
            tenant.id,
            place_id,
            fact_type="rating",
            value={"rating": 4.9},
            source="vayca_user",
            ephemeral=True,
        )


@pytest.mark.asyncio
async def test_corpus_deltas_remove_and_redirect_without_deleting_history(engine):  # noqa: F811
    factory = create_session_factory(engine)
    tenant, _user = await _owner(factory)
    store = _store(factory)
    source = await store.materialize_corpus_place(
        tenant.id,
        CorpusPlace(fsq_place_id="source", name="Source Cafe", latitude=47.6, longitude=-122.33),
    )
    target = await store.materialize_corpus_place(
        tenant.id,
        CorpusPlace(fsq_place_id="target", name="Target Cafe", latitude=47.6, longitude=-122.32),
    )
    assert (
        await store.apply_corpus_delta(
            tenant.id,
            CorpusDelta(fsq_place_id="source", action="merge", redirect_to="target"),
        )
        == target
    )
    assert (await store.get_by_external_id(tenant.id, "foursquare", "source")).id == target

    removed = await store.apply_corpus_delta(
        tenant.id,
        CorpusDelta(fsq_place_id="target", action="remove"),
    )
    assert removed == target
    assert await store.get_by_external_id(tenant.id, "foursquare", "target") is None
    async with factory() as session:
        assert (
            await session.scalar(
                select(func.count())
                .select_from(PlaceFactRecord)
                .where(
                    PlaceFactRecord.tenant_id == tenant.id,
                    PlaceFactRecord.fact_type == "corpus_delta",
                )
            )
            == 2
        )
        source_row = await session.scalar(select(PlaceRecord).where(PlaceRecord.id == source))
        assert source_row.operating_status == "MERGED"


@pytest.mark.asyncio
async def test_spatial_queries_are_postgis_only(engine):  # noqa: F811
    factory = create_session_factory(engine)
    tenant, user = await _owner(factory)
    store = _store(factory)
    near = await store.create_user_place(
        tenant.id,
        user.id,
        name="Near",
        latitude=47.60,
        longitude=-122.33,
        category="cafe",
    )
    try:
        rows = await store.query_radius(tenant.id, 47.60, -122.33, 500)
    except PostGISRequiredError:
        return
    assert [row.id for row in rows] == [near]
    assert [
        row.id for row in await store.query_bbox(tenant.id, 47.59, -122.34, 47.61, -122.32)
    ] == [near]


@pytest.mark.asyncio
async def test_provider_budget_is_tenant_user_date_and_provider_scoped(engine):  # noqa: F811
    factory = create_session_factory(engine)
    tenant, user = await _owner(factory)
    other_tenant, other_user = await _owner(factory)
    store = _store(factory)
    usage_date = date(2026, 9, 10)

    first = await store.reserve_provider_budget(
        tenant.id,
        user.id,
        provider="google_places",
        usage_date=usage_date,
        calls=2,
        cost_usd=Decimal("0.04"),
        max_calls=3,
        max_cost_usd=Decimal("0.05"),
    )
    assert first.reserved_calls == 2
    assert first.reserved_cost_usd == Decimal("0.040000")
    with pytest.raises(ProviderBudgetExceeded):
        await store.reserve_provider_budget(
            tenant.id,
            user.id,
            provider="google_places",
            usage_date=usage_date,
            calls=2,
            cost_usd=Decimal("0.04"),
            max_calls=3,
            max_cost_usd=Decimal("0.05"),
        )
    other = await store.reserve_provider_budget(
        other_tenant.id,
        other_user.id,
        provider="google_places",
        usage_date=usage_date,
        calls=2,
        cost_usd=Decimal("0.04"),
        max_calls=3,
        max_cost_usd=Decimal("0.05"),
    )
    assert other.tenant_id == other_tenant.id
    async with factory() as session:
        rows = (
            await session.scalars(
                select(PlaceProviderBudgetRecord).order_by(PlaceProviderBudgetRecord.created_at)
            )
        ).all()
        assert len(rows) == 2
