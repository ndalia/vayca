import asyncio
from datetime import UTC, date, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import select
from tests.integration.test_postgres_persistence import engine, pytestmark  # noqa: F401

from vayca_agent.db.models import Invitation, ShareGrant, TripAccess, TripAccessSession
from vayca_agent.db.repositories import Repository, TenantScopeError
from vayca_agent.db.session import create_session_factory
from vayca_agent.domain.enums import Channel, TripItemKind
from vayca_agent.services.coordinator import ApplicationCoordinator
from vayca_agent.services.shared_context import compile_trip_context
from vayca_agent.services.social import (
    ShareUnavailable,
    can_view_trip,
    claim_share,
    copy_trip,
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
        await repo.create_channel_identity(
            tenant.id,
            provider="alternate",
            channel=Channel.APP,
            external_identity=identity.external_identity,
            user_id=editor.id,
            display_name="Editor",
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
        with pytest.raises(ShareUnavailable):
            await claim_share(
                repo,
                tenant.id,
                editor.id,
                share["token"],
                recipient_binding=identity.external_identity,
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


@pytest.mark.asyncio
async def test_make_mine_shifts_flexible_plans_and_keeps_recipient_preferences_private(engine):  # noqa: F811
    factory = create_session_factory(engine)
    async with factory() as session:
        repo = Repository(session)
        tenant = await repo.create_tenant("personalized-copy", "Personalized copy")
        owner = await repo.create_user(tenant.id, display_name="Owner")
        recipient = await repo.create_user(tenant.id, display_name="Recipient")
        trip = await repo.create_trip(
            tenant.id,
            owner_user_id=owner.id,
            name="Paris plan",
            destination="Paris",
            starts_on=date(2026, 10, 1),
            ends_on=date(2026, 10, 2),
            timezone="Europe/Paris",
        )
        for index, hour in enumerate((9, 11, 14), start=1):
            await repo.create_trip_item(
                tenant.id,
                trip_id=trip.id,
                kind=TripItemKind.ACTIVITY,
                title=f"Activity {index}",
                starts_at=datetime(2026, 10, 1, hour, tzinfo=UTC),
                ends_at=datetime(2026, 10, 1, hour, tzinfo=UTC) + timedelta(hours=1),
                timezone="Europe/Paris",
                metadata={
                    "plan_managed": True,
                    "plan_status": "planned",
                    "plan_order": index,
                    "plan_order_date": "2026-10-01",
                },
            )
        await repo.create_trip_item(
            tenant.id,
            trip_id=trip.id,
            kind=TripItemKind.ACTIVITY,
            title="Day two activity",
            starts_at=datetime(2026, 10, 2, 10, tzinfo=UTC),
            ends_at=datetime(2026, 10, 2, 11, tzinfo=UTC),
            timezone="Europe/Paris",
            metadata={
                "plan_managed": True,
                "plan_status": "planned",
                "plan_order": 1,
                "plan_order_date": "2026-10-02",
            },
        )
        share = await create_share(
            repo,
            tenant.id,
            owner.id,
            trip.id,
            permissions={"view": True, "copy": True},
        )
        await claim_share(repo, tenant.id, recipient.id, share["token"])
        request_id = uuid4()
        result = await copy_trip(
            repo,
            tenant.id,
            recipient.id,
            trip.id,
            request_id=request_id,
            starts_on=date(2026, 10, 8),
            ends_on=date(2026, 10, 9),
            base_area="  Le   Marais  ",
            pace="relaxed",
        )
        assert result["adaptation"] == {
            "starts_on": date(2026, 10, 8),
            "ends_on": date(2026, 10, 9),
            "pace": "relaxed",
            "base_area": "Le Marais",
            "shifted_plans": 4,
            "saved_ideas": 1,
        }
        copied = await repo.get_trip(tenant.id, result["trip_id"])
        assert copied is not None
        assert (copied.starts_on, copied.ends_on) == (date(2026, 10, 8), date(2026, 10, 9))
        items = await repo.list_trip_items(tenant.id, copied.id)
        assert sum(item.starts_at is None for item in items) == 1
        compiled = await compile_trip_context(repo, tenant.id, recipient.id, copied.id, "itinerary")
        preference_text = " ".join(
            str(fact.value.get("text", "")) for fact in compiled.relevant_facts
        )
        assert "relaxed" in preference_text
        assert "Le Marais" in preference_text
        conversations = await repo.list_conversations(tenant.id, owner_user_id=recipient.id)
        assert any(
            (conversation.metadata_json or {}).get("itinerary_question", {}).get("trip_id")
            == str(copied.id)
            for conversation in conversations
        )
        duplicate = await copy_trip(
            repo,
            tenant.id,
            recipient.id,
            trip.id,
            request_id=request_id,
            starts_on=date(2026, 10, 8),
            ends_on=date(2026, 10, 9),
            base_area="Le Marais",
            pace="relaxed",
        )
        assert duplicate["already_copied"] is True
        with pytest.raises(ValueError, match="reused with different details"):
            await copy_trip(
                repo,
                tenant.id,
                recipient.id,
                trip.id,
                request_id=request_id,
                starts_on=date(2026, 10, 8),
                ends_on=date(2026, 10, 9),
                base_area="Saint-Germain",
                pace="relaxed",
            )


@pytest.mark.asyncio
async def test_make_mine_rejects_dates_that_move_a_flight(engine):  # noqa: F811
    factory = create_session_factory(engine)
    async with factory() as session:
        repo = Repository(session)
        tenant = await repo.create_tenant("fixed-copy", "Fixed copy")
        owner = await repo.create_user(tenant.id, display_name="Owner")
        trip = await repo.create_trip(
            tenant.id,
            owner_user_id=owner.id,
            name="Flight plan",
            destination="Paris",
            starts_on=date(2026, 10, 1),
            ends_on=date(2026, 10, 2),
            timezone="Europe/Paris",
        )
        await repo.create_trip_item(
            tenant.id,
            trip_id=trip.id,
            kind=TripItemKind.FLIGHT,
            title="Outbound flight",
            starts_at=datetime(2026, 10, 1, 8, tzinfo=UTC),
            ends_at=datetime(2026, 10, 1, 10, tzinfo=UTC),
            timezone="Europe/Paris",
        )
        with pytest.raises(ValueError, match="flight, booking, or imported plan"):
            await copy_trip(
                repo,
                tenant.id,
                owner.id,
                trip.id,
                request_id=uuid4(),
                starts_on=date(2026, 10, 8),
                ends_on=date(2026, 10, 9),
                base_area="Le Marais",
                pace="balanced",
            )


@pytest.mark.asyncio
async def test_completed_trip_feedback_orders_memories_and_shares_only_visits(engine):  # noqa: F811
    import json
    from uuid import UUID

    from tests.integration.test_channel_linking import envelope, setup

    from vayca_agent.api.itinerary import (
        TripMemoryCaptureRequest,
        TripMemoryItemRequest,
        capture_browser_trip_memories,
        get_agenda,
    )
    from vayca_agent.db.models import FriendRequest, PlaceRecord, TripItem
    from vayca_agent.db.session import UnitOfWork
    from vayca_agent.domain.enums import TripStatus
    from vayca_agent.services.plans import PlanInput, issue_grant, save_plan
    from vayca_agent.services.social import friend_visit_counts

    factory, tenant, _, owner, friend = await setup(engine)
    coordinator = ApplicationCoordinator(factory)
    source = envelope(tenant, "").model_copy(update={"user_id": owner})
    await coordinator.persist_message(source, thread_id=source.external_thread_id)
    visited_place = PlaceRecord(
        id=uuid4(),
        tenant_id=tenant,
        canonical_name="City Museum",
        normalized_name="city museum",
        primary_category="museum",
    )
    loved_place = PlaceRecord(
        id=uuid4(),
        tenant_id=tenant,
        canonical_name="Garden Cafe",
        normalized_name="garden cafe",
        primary_category="restaurant",
    )
    day = date(2020, 9, 12)
    async with UnitOfWork(factory) as uow:
        trip = await uow.repo.create_trip(
            tenant,
            owner_user_id=owner,
            name="Paris",
            destination="Paris",
            starts_on=day,
            ends_on=day,
            timezone="UTC",
            status=TripStatus.COMPLETED,
        )
        uow.session.add_all([visited_place, loved_place])
        await uow.session.flush()
        visited = await save_plan(
            uow.repo,
            tenant,
            owner,
            trip.id,
            PlanInput(
                title="City Museum",
                kind="activity",
                location="Paris",
                starts_local="2020-09-12T10:00",
                duration_minutes=60,
                timezone="UTC",
            ),
        )
        loved = await save_plan(
            uow.repo,
            tenant,
            owner,
            trip.id,
            PlanInput(
                title="Garden Cafe",
                kind="dining",
                location="Paris",
                starts_local="2020-09-12T11:00",
                duration_minutes=60,
                timezone="UTC",
            ),
        )
        for item_id, place in ((visited["id"], visited_place), (loved["id"], loved_place)):
            item = await uow.session.get(TripItem, UUID(item_id))
            item.metadata_json = {
                **item.metadata_json,
                "canonical_place_id": str(place.id),
            }
        owner_person = await ensure_user_person(uow.repo, tenant, owner)
        friend_person = await ensure_user_person(uow.repo, tenant, friend)
        uow.session.add(
            FriendRequest(
                tenant_id=tenant,
                sender_person_id=owner_person.id,
                recipient_person_id=friend_person.id,
                status="accepted",
                accepted_at=datetime.now(UTC),
            )
        )
        token = await issue_grant(uow.repo, source, trip.id)

    auth = (coordinator, (tenant, owner, trip.id), token)
    current = json.loads((await get_agenda(auth)).body)
    response = await capture_browser_trip_memories(
        TripMemoryCaptureRequest(
            expected_revision=datetime.fromisoformat(current["trip"]["revision"]),
            items=[
                TripMemoryItemRequest(item_id=UUID(visited["id"]), action="visited"),
                TripMemoryItemRequest(item_id=UUID(loved["id"]), action="loved"),
            ],
            share_with_friends=True,
            pace_decision="relaxed",
        ),
        auth,
    )
    assert json.loads(response.body)["shared_items"] == 1

    recap = json.loads((await get_agenda(auth)).body)["trip"]["memory_summary"]
    assert [item["action"] for item in recap] == ["visited", "loved"]
    assert [item["shared"] for item in recap] == [True, False]
    async with UnitOfWork(factory) as uow:
        counts = await friend_visit_counts(
            uow.repo, tenant, friend, {visited_place.id, loved_place.id}
        )
        next_trip = await uow.repo.create_trip(
            tenant,
            owner_user_id=owner,
            name="Next Paris trip",
            destination="Paris",
            starts_on=date(2026, 10, 1),
            ends_on=date(2026, 10, 2),
            timezone="Europe/Paris",
        )
        context = await compile_trip_context(uow.repo, tenant, owner, next_trip.id, "itinerary")
    assert counts == {visited_place.id: 1}
    assert any(
        fact.kind == "pace" and fact.value["text"] == "relaxed" for fact in context.soft_preferences
    )


@pytest.mark.asyncio
async def test_completed_trip_can_be_preserved_privately_without_place_feedback(engine):  # noqa: F811
    import json

    from tests.integration.test_channel_linking import envelope, setup

    from vayca_agent.api.itinerary import (
        TripMemoryCaptureRequest,
        capture_browser_trip_memories,
        get_agenda,
    )
    from vayca_agent.db.models import DomainEvent
    from vayca_agent.db.session import UnitOfWork
    from vayca_agent.domain.enums import TripStatus
    from vayca_agent.services.plans import issue_grant

    factory, tenant, _, owner, _ = await setup(engine)
    coordinator = ApplicationCoordinator(factory)
    source = envelope(tenant, "").model_copy(update={"user_id": owner})
    await coordinator.persist_message(source, thread_id=source.external_thread_id)
    day = date(2020, 9, 12)
    async with UnitOfWork(factory) as uow:
        trip = await uow.repo.create_trip(
            tenant,
            owner_user_id=owner,
            name="Paris",
            destination="Paris",
            starts_on=day,
            ends_on=day,
            timezone="UTC",
            status=TripStatus.COMPLETED,
        )
        token = await issue_grant(uow.repo, source, trip.id)

    auth = (coordinator, (tenant, owner, trip.id), token)
    current = json.loads((await get_agenda(auth)).body)
    response = await capture_browser_trip_memories(
        TripMemoryCaptureRequest(
            expected_revision=datetime.fromisoformat(current["trip"]["revision"]),
            items=[],
            share_with_friends=False,
            pace_decision="skip",
        ),
        auth,
    )
    result = json.loads(response.body)

    assert result["captured"] is True
    assert result["already_captured"] is False
    assert result["interaction_events"] == 0
    assert result["shared_items"] == 0
    preserved = json.loads((await get_agenda(auth)).body)["trip"]
    assert preserved["memory_captured"] is True
    assert preserved["memory_summary"] == []
    assert preserved["memory_pace_decision"] == "skip"
    async with UnitOfWork(factory) as uow:
        event = await uow.session.scalar(
            select(DomainEvent).where(
                DomainEvent.tenant_id == tenant,
                DomainEvent.idempotency_key == f"trip-memory-captured:{owner}:{trip.id}",
            )
        )
        assert event is not None
        assert event.payload["visibility"] == "private"
        assert event.payload["selected_items"] == 0
        assert event.payload["interaction_events"] == 0
