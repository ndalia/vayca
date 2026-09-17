import importlib.util
from datetime import date
from pathlib import Path
from uuid import NAMESPACE_URL, uuid4, uuid5

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from pydantic import ValidationError
from sqlalchemy import select, text
from tests.integration.test_postgres_persistence import engine, pytestmark  # noqa: F401

from vayca_agent.db.models import (
    ContextMembership,
    DomainEvent,
    Person,
    SharedSpace,
    TripAccess,
)
from vayca_agent.db.repositories import Repository, TenantScopeError
from vayca_agent.db.session import create_session_factory
from vayca_agent.domain.context import ContextFact, ContextGrant
from vayca_agent.services.shared_context import (
    add_context_fact,
    compile_trip_context,
    grant_context_fact,
)
from vayca_agent.services.social import ensure_user_person


def _load_migration():
    path = Path(__file__).parents[2] / "migrations" / "versions" / "0026_shared_context.py"
    spec = importlib.util.spec_from_file_location("vayca_shared_context_0026", path)
    if spec is None or spec.loader is None:
        raise RuntimeError("could not load shared-context migration")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _upgrade(connection, migration) -> None:
    context = MigrationContext.configure(connection)
    with Operations.context(context):
        migration.upgrade()


@pytest.mark.asyncio
async def test_fact_grants_require_owner_and_track_revoke_regrant_without_duplicate_events(engine):  # noqa: F811
    factory = create_session_factory(engine)
    async with factory() as session:
        repo = Repository(session)
        tenant = await repo.create_tenant("context-grants", "Context grants")
        owner = await repo.create_user(tenant.id, display_name="Owner")
        peer = await repo.create_user(tenant.id, display_name="Peer")
        trip = await _trip(repo, tenant.id, owner.id, members=(peer.id,))
        person = await ensure_user_person(repo, tenant.id, owner.id)
        private = await add_context_fact(
            repo,
            tenant.id,
            owner.id,
            ContextFact(
                tenant_id=tenant.id,
                owner_person_id=person.id,
                subject_id=person.id,
                kind="dietary",
                value={"text": "vegetarian"},
                strength="hard",
                provenance={"source_type": "user_explicit", "source_id": "private-diet"},
            ),
        )
        grant = ContextGrant(
            tenant_id=tenant.id, fact_id=private.id, space_id=trip.shared_space_id, allow_use=True
        )
        with pytest.raises(TenantScopeError):
            await grant_context_fact(repo, tenant.id, peer.id, grant)
        await grant_context_fact(repo, tenant.id, owner.id, grant)
        assert not (
            await compile_trip_context(repo, tenant.id, owner.id, trip.id, "dining")
        ).hard_constraints
        grant.allow_disclosure = True
        await grant_context_fact(repo, tenant.id, owner.id, grant)
        assert (
            await compile_trip_context(repo, tenant.id, owner.id, trip.id, "dining")
        ).hard_constraints
        grant.active = False
        await grant_context_fact(repo, tenant.id, owner.id, grant)
        assert not (
            await compile_trip_context(repo, tenant.id, owner.id, trip.id, "dining")
        ).hard_constraints
        grant.active = True
        await grant_context_fact(repo, tenant.id, owner.id, grant)
        await grant_context_fact(repo, tenant.id, owner.id, grant)
        events = (
            await session.scalars(
                select(DomainEvent).where(
                    DomainEvent.tenant_id == tenant.id,
                    DomainEvent.event_type == "context.grant_changed",
                )
            )
        ).all()
        assert len(events) == 4


async def _trip(repo, tenant_id, owner_id, *, members=()):
    return await repo.create_trip(
        tenant_id,
        owner_user_id=owner_id,
        name="Context test",
        destination="Paris",
        starts_on=date(2026, 10, 1),
        ends_on=date(2026, 10, 3),
        member_user_ids=members,
    )


@pytest.mark.asyncio
async def test_new_trip_creates_private_space_owner_membership_and_compiles_preference(  # noqa: F811
    engine,  # noqa: F811
):
    factory = create_session_factory(engine)
    async with factory() as session:
        repo = Repository(session)
        tenant = await repo.create_tenant("context-solo", "Context solo")
        owner = await repo.create_user(tenant.id, display_name="Owner")
        trip = await _trip(repo, tenant.id, owner.id)
        await repo.create_preference(
            tenant.id,
            user_id=owner.id,
            preference_key="food_style",
            value={"text": "small local restaurants"},
            source="user_explicit",
        )
        await repo.create_preference(
            tenant.id,
            user_id=owner.id,
            preference_key="travel_interests",
            value={"text": "museums and hiking"},
            source="user_explicit",
        )
        person = (
            await session.execute(
                select(Person).where(
                    Person.tenant_id == tenant.id,
                    Person.linked_user_id == owner.id,
                )
            )
        ).scalar_one()
        space = await session.scalar(
            select(SharedSpace).where(
                SharedSpace.tenant_id == tenant.id,
                SharedSpace.id == trip.shared_space_id,
            )
        )
        membership = await session.scalar(
            select(ContextMembership).where(
                ContextMembership.tenant_id == tenant.id,
                ContextMembership.space_id == trip.shared_space_id,
                ContextMembership.person_id == person.id,
            )
        )
        compiled = await compile_trip_context(repo, tenant.id, owner.id, trip.id, "itinerary")
        assert space is not None
        assert (space.type, space.visibility) == ("trip", "private")
        assert membership is not None
        assert (membership.role, membership.status) == ("owner", "active")
        assert compiled.participant_ids == [person.id]
        assert any(
            fact.kind == "cuisine" and fact.value["text"] == "small local restaurants"
            for fact in compiled.relevant_facts
        )
        assert any(
            fact.kind == "activity" and fact.value["text"] == "museums and hiking"
            for fact in compiled.relevant_facts
        )


@pytest.mark.asyncio
async def test_context_is_tenant_scoped_and_canonical_access_blocks_private_fact(  # noqa: F811
    engine,  # noqa: F811
):
    factory = create_session_factory(engine)
    async with factory() as session:
        repo = Repository(session)
        first = await repo.create_tenant("context-first", "Context first")
        second = await repo.create_tenant("context-second", "Context second")
        owner = await repo.create_user(first.id, display_name="Owner")
        other = await repo.create_user(second.id, display_name="Other")
        first_trip = await _trip(repo, first.id, owner.id)
        second_trip = await _trip(repo, second.id, other.id)
        with pytest.raises(TenantScopeError):
            await compile_trip_context(repo, first.id, owner.id, second_trip.id, "dining")

        owner_person = await ensure_user_person(repo, first.id, owner.id)
        peer = await repo.create_user(first.id, display_name="Peer")
        await ensure_user_person(repo, first.id, peer.id)
        private = await add_context_fact(
            repo,
            first.id,
            owner.id,
            ContextFact(
                tenant_id=first.id,
                owner_person_id=owner_person.id,
                subject_id=owner_person.id,
                kind="cuisine",
                value={"text": "owner private cuisine"},
                strength="strong",
                visibility="private",
                provenance={"source_type": "user_explicit", "source_id": "private"},
            ),
        )
        await repo.session.flush()
        await repo.session.execute(
            TripAccess.__table__.insert().values(
                id=uuid4(),
                tenant_id=first.id,
                trip_id=first_trip.id,
                user_id=peer.id,
                permission_set={"view": True},
            )
        )
        compiled = await compile_trip_context(repo, first.id, owner.id, first_trip.id, "dining")
        assert private.id not in {fact.id for fact in compiled.relevant_facts}


@pytest.mark.asyncio
async def test_derived_budget_is_shared_but_private_preference_is_not(  # noqa: F811
    engine,  # noqa: F811
):
    factory = create_session_factory(engine)
    async with factory() as session:
        repo = Repository(session)
        tenant = await repo.create_tenant("context-derived", "Context derived")
        owner = await repo.create_user(tenant.id, display_name="Owner")
        peer = await repo.create_user(tenant.id, display_name="Peer")
        trip = await _trip(repo, tenant.id, owner.id, members=(peer.id,))
        people = (
            (
                await session.execute(
                    select(Person).where(
                        Person.tenant_id == tenant.id,
                        Person.linked_user_id.in_([owner.id, peer.id]),
                    )
                )
            )
            .scalars()
            .all()
        )
        by_user = {person.linked_user_id: person.id for person in people}
        private = await add_context_fact(
            repo,
            tenant.id,
            owner.id,
            ContextFact(
                tenant_id=tenant.id,
                owner_person_id=by_user[owner.id],
                subject_id=by_user[owner.id],
                kind="cuisine",
                value={"text": "secret private cuisine"},
                strength="strong",
                visibility="private",
                provenance={"source_type": "user_explicit", "source_id": "private"},
            ),
        )
        derived = await add_context_fact(
            repo,
            tenant.id,
            owner.id,
            ContextFact(
                tenant_id=tenant.id,
                owner_person_id=by_user[owner.id],
                subject_id=by_user[owner.id],
                kind="budget",
                value={"amount": 80, "currency": "USD"},
                strength="hard",
                space_id=trip.shared_space_id,
                visibility="derived",
                provenance={
                    "source_type": "derived",
                    "source_id": str(private.id),
                    "source_person_id": by_user[owner.id],
                    "source_space_id": trip.shared_space_id,
                },
            ),
        )
        compiled = await compile_trip_context(
            repo,
            tenant.id,
            owner.id,
            trip.id,
            "dining",
            participant_ids=[by_user[owner.id], by_user[peer.id]],
        )
        assert derived.id in {fact.id for fact in compiled.relevant_facts}
        assert private.id not in {fact.id for fact in compiled.relevant_facts}
        events = (
            (
                await session.execute(
                    select(DomainEvent).where(
                        DomainEvent.tenant_id == tenant.id,
                        DomainEvent.event_type.in_(
                            ("context.preference_added", "context.grant_changed")
                        ),
                    )
                )
            )
            .scalars()
            .all()
        )
        assert len(events) == 2
        assert all("value" not in event.payload for event in events)


@pytest.mark.asyncio
async def test_malformed_fact_payload_is_rejected_before_persistence(  # noqa: F811
    engine,  # noqa: F811
):
    factory = create_session_factory(engine)
    async with factory() as session:
        repo = Repository(session)
        tenant = await repo.create_tenant("context-invalid", "Context invalid")
        owner = await repo.create_user(tenant.id, display_name="Owner")
        await _trip(repo, tenant.id, owner.id)
        person = (
            await session.execute(
                select(Person).where(
                    Person.tenant_id == tenant.id,
                    Person.linked_user_id == owner.id,
                )
            )
        ).scalar_one()
        with pytest.raises(ValidationError):
            await add_context_fact(
                repo,
                tenant.id,
                owner.id,
                {
                    "tenant_id": tenant.id,
                    "owner_person_id": person.id,
                    "subject_id": person.id,
                    "kind": "budget",
                    "value": {"amount": "a little", "currency": "USD"},
                    "strength": "hard",
                    "visibility": "private",
                    "provenance": {"source_type": "user_explicit", "source_id": "bad"},
                },
            )


@pytest.mark.asyncio
async def test_shared_context_migration_backfills_existing_trip_idempotently(  # noqa: F811
    engine,  # noqa: F811
):
    factory = create_session_factory(engine)
    migration = _load_migration()
    async with factory() as session:
        repo = Repository(session)
        tenant = await repo.create_tenant("context-migration", "Context migration")
        owner = await repo.create_user(tenant.id, display_name="Owner")
        trip = await _trip(repo, tenant.id, owner.id)
        old_space_id = trip.shared_space_id
        await session.execute(text("ALTER TABLE trips ALTER COLUMN shared_space_id DROP NOT NULL"))
        await session.execute(
            text(
                "UPDATE trips SET shared_space_id = NULL "
                "WHERE tenant_id = :tenant_id AND id = :trip_id"
            ),
            {"tenant_id": tenant.id, "trip_id": trip.id},
        )
        await session.execute(
            text(
                "DELETE FROM context_memberships "
                "WHERE tenant_id = :tenant_id AND space_id = :space_id"
            ),
            {"tenant_id": tenant.id, "space_id": old_space_id},
        )
        await session.execute(
            text("DELETE FROM shared_spaces WHERE tenant_id = :tenant_id AND id = :space_id"),
            {"tenant_id": tenant.id, "space_id": old_space_id},
        )
        # Exercise the real pre-0026 shape, including a traveler with no social
        # identity yet. Merely clearing the new column would miss both branches.
        await session.execute(text("ALTER TABLE trips DROP COLUMN shared_space_id CASCADE"))
        await session.execute(
            text("DELETE FROM user_person_links WHERE tenant_id = :tenant_id"),
            {"tenant_id": tenant.id},
        )
        await session.execute(
            text("DELETE FROM people WHERE tenant_id = :tenant_id"),
            {"tenant_id": tenant.id},
        )
        await session.execute(
            text("DELETE FROM graph_entities WHERE tenant_id = :tenant_id"),
            {"tenant_id": tenant.id},
        )
        await session.execute(
            text("DELETE FROM graph_entity_types WHERE tenant_id = :tenant_id"),
            {"tenant_id": tenant.id},
        )
        await session.commit()

    async with engine.begin() as connection:
        await connection.run_sync(lambda sync: _upgrade(sync, migration))
        await connection.run_sync(lambda sync: _upgrade(sync, migration))

    async with factory() as session:
        trip_row = (
            await session.execute(
                text(
                    "SELECT shared_space_id FROM trips "
                    "WHERE tenant_id = :tenant_id AND id = :trip_id"
                ),
                {"tenant_id": tenant.id, "trip_id": trip.id},
            )
        ).scalar_one()
        expected_space_id = uuid5(NAMESPACE_URL, f"vayca:shared-space:{tenant.id}:{trip.id}")
        assert trip_row == expected_space_id
        membership = await session.scalar(
            select(ContextMembership).where(
                ContextMembership.tenant_id == tenant.id,
                ContextMembership.space_id == expected_space_id,
            )
        )
        assert membership is not None
        assert (membership.role, membership.status) == ("owner", "active")
