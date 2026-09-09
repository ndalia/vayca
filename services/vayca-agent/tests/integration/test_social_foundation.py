import asyncio
from datetime import date

import pytest
from sqlalchemy import select
from tests.integration.test_postgres_persistence import engine, pytestmark  # noqa: F401

from vayca_agent.db.models import ShareGrant
from vayca_agent.db.repositories import Repository, TenantScopeError
from vayca_agent.db.session import create_session_factory
from vayca_agent.domain.enums import TripItemKind
from vayca_agent.services.coordinator import ApplicationCoordinator
from vayca_agent.services.social import (
    ShareUnavailable,
    can_view_trip,
    claim_share,
    create_share,
    preview_share,
    revoke_access,
    revoke_share,
)


@pytest.mark.asyncio
async def test_share_claim_is_idempotent_and_revocable(engine):  # noqa: F811
    factory = create_session_factory(engine)
    async with factory() as session:
        repo = Repository(session)
        tenant = await repo.create_tenant("social-owner", "Social owner")
        owner = await repo.create_user(tenant.id, display_name="Owner")
        peer = await repo.create_user(tenant.id, display_name="Peer")
        trip = await repo.create_trip(
            tenant.id,
            owner_user_id=owner.id,
            name="Private Italy",
            destination="Italy",
            starts_on=date(2026, 10, 1),
            ends_on=date(2026, 10, 7),
        )
        await repo.create_trip_item(
            tenant.id,
            trip_id=trip.id,
            kind=TripItemKind.FLIGHT,
            title="Private flight",
            external_id="UA123",
            confirmation_code="SECRET",
        )
        share = await create_share(repo, tenant.id, owner.id, trip.id)
        token = share["token"]
        await session.commit()

    async with factory() as session:
        repo = Repository(session)
        assert (await preview_share(repo, token))["status"] == "available"
        grant = (
            await session.execute(select(ShareGrant).where(ShareGrant.token_hash.is_not(None)))
        ).scalar_one()
        assert grant.claims_count == 0

    async with factory() as session:
        result = await claim_share(Repository(session), tenant.id, peer.id, token)
        await session.commit()
        assert result["already_claimed"] is False

    async with factory() as session:
        result = await claim_share(Repository(session), tenant.id, peer.id, token)
        assert result["already_claimed"] is True
        assert await can_view_trip(Repository(session), tenant.id, peer.id, trip.id)

    async with factory() as session:
        assert (await revoke_share(Repository(session), tenant.id, owner.id, token))["revoked"]
        await session.commit()
    async with factory() as session:
        revoked = await revoke_access(Repository(session), tenant.id, owner.id, trip.id, peer.id)
        assert revoked["revoked"]
        assert not await can_view_trip(Repository(session), tenant.id, peer.id, trip.id)
        await session.commit()

    with pytest.raises(TenantScopeError):
        await ApplicationCoordinator(factory).get_trip(tenant.id, peer.id, trip.id)


@pytest.mark.asyncio
async def test_share_claim_max_claims_is_serialized(engine):  # noqa: F811
    factory = create_session_factory(engine)
    async with factory() as session:
        repo = Repository(session)
        tenant = await repo.create_tenant("social-concurrency", "Social concurrency")
        owner = await repo.create_user(tenant.id, display_name="Owner")
        first = await repo.create_user(tenant.id, display_name="First")
        second = await repo.create_user(tenant.id, display_name="Second")
        trip = await repo.create_trip(
            tenant.id,
            owner_user_id=owner.id,
            name="Concurrency trip",
            starts_on=date(2026, 11, 1),
            ends_on=date(2026, 11, 2),
        )
        share = await create_share(repo, tenant.id, owner.id, trip.id, max_claims=1)
        token = share["token"]
        await session.commit()

    async def attempt(user_id):
        async with factory() as session:
            try:
                async with session.begin():
                    return await claim_share(Repository(session), tenant.id, user_id, token)
            except ShareUnavailable:
                return "unavailable"

    results = await asyncio.gather(attempt(first.id), attempt(second.id))
    assert sum(result != "unavailable" for result in results) == 1
