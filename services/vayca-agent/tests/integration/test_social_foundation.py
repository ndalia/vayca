import asyncio
from datetime import UTC, date, datetime

import pytest
from sqlalchemy import select
from tests.integration.test_postgres_persistence import engine, pytestmark  # noqa: F401

from vayca_agent.db.models import Invitation, ShareGrant, TripAccess, TripAccessSession
from vayca_agent.db.repositories import Repository, TenantScopeError
from vayca_agent.db.session import create_session_factory
from vayca_agent.domain.enums import Channel, TripItemKind
from vayca_agent.domain.messages import IncomingEnvelope
from vayca_agent.services.coordinator import ApplicationCoordinator
from vayca_agent.services.runtime import Runtime
from vayca_agent.services.social import (
    ShareUnavailable,
    can_view_trip,
    claim_share,
    create_access_session,
    create_share,
    ensure_user_person,
    list_shared_trips,
    preview_share,
    resolve_access_session,
    resolve_public_view_share,
    revoke_access,
    revoke_share,
)


@pytest.mark.asyncio
async def test_recipient_bound_access_sessions_are_mode_aware_and_revocable(engine):  # noqa: F811
    factory = create_session_factory(engine)
    async with factory() as session:
        repo = Repository(session)
        tenant = await repo.create_tenant("durable-share", "Durable share")
        owner = await repo.create_user(tenant.id, display_name="Neha")
        peer = await repo.create_user(tenant.id, display_name="VK")
        editor = await repo.create_user(tenant.id, display_name="Editor")
        trip = await repo.create_trip(
            tenant.id,
            owner_user_id=owner.id,
            name="Paris itinerary",
            destination="Paris",
            starts_on=date(2026, 10, 1),
            ends_on=date(2026, 10, 3),
        )
        identity = await repo.create_channel_identity(
            tenant.id,
            provider="whatsapp",
            channel=Channel.WHATSAPP,
            external_identity="+15550000001",
            user_id=peer.id,
            display_name="VK",
        )
        person = await ensure_user_person(repo, tenant.id, peer.id)
        editor_person = await ensure_user_person(repo, tenant.id, editor.id)
        assert identity.user_id == peer.id
        share = await create_share(
            repo,
            tenant.id,
            owner.id,
            trip.id,
            intended_person_id=person.id,
            recipient_binding=identity.external_identity,
            idempotency_key="message:share:1",
        )
        with pytest.raises(ShareUnavailable):
            await resolve_public_view_share(repo, share["token"])
        await session.flush()
        duplicate = await create_share(
            repo,
            tenant.id,
            owner.id,
            trip.id,
            intended_person_id=person.id,
            recipient_binding=identity.external_identity,
            idempotency_key="message:share:1",
        )
        assert duplicate["already_created"] is True
        editor_identity = await repo.create_channel_identity(
            tenant.id,
            provider="whatsapp",
            channel=Channel.WHATSAPP,
            external_identity="+15550000002",
            user_id=editor.id,
            display_name="Editor",
        )
        edit_share = await create_share(
            repo,
            tenant.id,
            owner.id,
            trip.id,
            permissions={"view": True, "edit": True},
            intended_person_id=editor_person.id,
            recipient_binding=editor_identity.external_identity,
        )
        await session.flush()
        assert len((await session.execute(select(Invitation))).scalars().all()) == 2
        assert (share["expires_at"] - datetime.now(UTC)).days in {29, 30}
        await session.commit()

    async with factory() as session:
        repo = Repository(session)
        with pytest.raises(ShareUnavailable):
            await claim_share(
                repo,
                tenant.id,
                peer.id,
                share["token"],
                recipient_binding="+15550000002",
            )
        claimed = await claim_share(
            repo,
            tenant.id,
            peer.id,
            share["token"],
            recipient_binding=identity.external_identity,
        )
        session_view = await create_access_session(repo, tenant.id, peer.id, trip.id)
        assert session_view["token"] not in (
            await session.scalar(select(TripAccessSession.token_hash))
        )
        resolved = await resolve_access_session(repo, session_view["token"])
        assert resolved["scope"] == (tenant.id, peer.id, trip.id)
        assert (await list_shared_trips(repo, tenant.id, peer.id))[0]["owner_label"] == "Neha"
        access = await session.get(TripAccess, claimed["access_id"])
        assert access is not None and access.permission_set["edit"] is False
        access.permission_set = {"view": True, "edit": True}
        await session.flush()
        with pytest.raises(TenantScopeError):
            await resolve_access_session(repo, session_view["token"], required="edit")
        access.permission_set = {"view": True, "edit": False}
        await session.flush()
        await claim_share(
            repo,
            tenant.id,
            editor.id,
            edit_share["token"],
            recipient_binding=editor_identity.external_identity,
        )
        session_edit = await create_access_session(repo, tenant.id, editor.id, trip.id, mode="edit")
        assert (await resolve_access_session(repo, session_edit["token"], required="edit"))[
            "mode"
        ] == "edit"
        with pytest.raises(TenantScopeError):
            await create_access_session(repo, tenant.id, peer.id, trip.id, mode="edit")
        await session.commit()

    async with factory() as session:
        repo = Repository(session)
        await revoke_access(repo, tenant.id, owner.id, trip.id, peer.id)
        await session.commit()
    async with factory() as session:
        with pytest.raises(TenantScopeError):
            await resolve_access_session(Repository(session), session_view["token"])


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
        share = await create_share(
            repo,
            tenant.id,
            owner.id,
            trip.id,
            permissions={"view": True, "save": False, "copy": False, "edit": False},
        )
        token = share["token"]
        await session.commit()

    async with factory() as session:
        repo = Repository(session)
        assert (await preview_share(repo, token))["status"] == "available"
        assert (await resolve_public_view_share(repo, token))["scope"] == (
            tenant.id,
            owner.id,
            trip.id,
        )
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
async def test_shared_query_redacts_flight_identifiers_before_status_lookup(  # noqa: F811
    engine,  # noqa: F811
    monkeypatch,
):
    factory = create_session_factory(engine)
    async with factory() as session:
        repo = Repository(session)
        tenant = await repo.create_tenant("shared-query-redaction", "Shared query redaction")
        owner = await repo.create_user(tenant.id, display_name="Owner")
        peer = await repo.create_user(tenant.id, display_name="Peer")
        trip = await repo.create_trip(
            tenant.id,
            owner_user_id=owner.id,
            name="Private flight trip",
            destination="SEA",
            starts_on=date(2026, 10, 1),
            ends_on=date(2026, 10, 3),
        )
        await repo.create_trip_item(
            tenant.id,
            trip_id=trip.id,
            kind=TripItemKind.FLIGHT,
            title="UA218",
            external_id="UA218",
            confirmation_code="SECRET",
            starts_at=datetime(2026, 10, 1, 15, tzinfo=UTC),
            location="SFO",
            metadata={
                "departure_airport": "SFO",
                "arrival_airport": "SEA",
                "departure_date": "2026-10-01",
                "private_note": "do not disclose",
            },
        )
        identity = await repo.create_channel_identity(
            tenant.id,
            provider="whatsapp",
            channel=Channel.WHATSAPP,
            external_identity="+15550000042",
            user_id=peer.id,
        )
        conversation = await repo.create_conversation(
            tenant.id,
            owner_user_id=peer.id,
            channel_identity_id=identity.id,
            provider="whatsapp",
            channel=Channel.WHATSAPP,
            external_thread_id=identity.external_identity,
        )
        share = await create_share(
            repo,
            tenant.id,
            owner.id,
            trip.id,
            permissions={"view": True, "save": False, "copy": False, "edit": False},
        )
        await session.commit()

    async with factory() as session:
        await claim_share(Repository(session), tenant.id, peer.id, share["token"])
        await session.commit()

    coordinator = ApplicationCoordinator(factory)
    envelope = IncomingEnvelope(
        tenant_id=tenant.id,
        user_id=peer.id,
        channel=Channel.WHATSAPP,
        provider="whatsapp",
        external_message_id="shared-status-query",
        external_thread_id=identity.external_identity,
        sender=identity.external_identity,
        timestamp=datetime.now(UTC),
        text="Is my flight delayed?",
        metadata={"conversation_id": str(conversation.id)},
    )
    projection = await coordinator.get_query_trip(envelope)
    shared_item = projection["items"][0]
    assert shared_item["external_id"] is None
    assert shared_item["confirmation_code"] is None
    assert shared_item["title"] == "flight"
    assert shared_item["metadata"] == {
        "departure_airport": "SFO",
        "arrival_airport": "SEA",
    }

    calls = []

    async def tracked(_coordinator, *args, **kwargs):
        calls.append((args, kwargs))
        return None

    monkeypatch.setattr(ApplicationCoordinator, "get_flight_status_by_identifier", tracked)
    reply = await Runtime(coordinator, graph=None)._flight_status_reply(
        envelope.text,
        projection,
        allow_live_providers=True,
    )
    assert "need its flight number" in reply
    assert calls == []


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
