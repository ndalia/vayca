"""Plan links, researched options and preference answers share their reply commit."""

import asyncio
from datetime import UTC, date, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select
from tests.integration.test_channel_linking import envelope, setup
from tests.integration.test_inbox import expire, runtime_for
from tests.integration.test_postgres_persistence import engine, pytestmark  # noqa: F401

from vayca_agent.db.models import Conversation, InboundWork, OutboundDelivery, TripItem
from vayca_agent.db.session import UnitOfWork, active_inbox
from vayca_agent.domain.enums import Channel, TripItemKind
from vayca_agent.services import outbox, recommendations
from vayca_agent.services.inbox import process, receive
from vayca_agent.services.plans import grant_scope, issue_grant
from vayca_agent.services.runtime import Runtime


async def conversation_state(factory):
    async with factory() as session:
        return [
            (row.id, row.metadata_json, row.updated_at)
            for row in await session.scalars(select(Conversation).order_by(Conversation.id))
        ]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "command,fault",
    [
        (command, fault)
        for command in (
            "view_link",
            "view_text",
            "tomorrow_empty",
            "tomorrow_plan",
            "recommend_link",
            "recommend_text",
            "interest_link",
            "interest_error",
        )
        for fault in ("reply", "committed")
    ]
    + [
        ("interest_link", "changed"),
        ("recommend_text", "owner_changed"),
        ("recommend_text", "trip_changed"),
        ("interest_link", "provider_crash"),
    ],
)
async def test_plan_reply_state_is_atomic(engine, monkeypatch, command, fault):  # noqa: F811
    factory, tenant, _, owner, peer = await setup(engine)
    runtime = runtime_for(factory, sent := [])
    source = envelope(tenant, "").model_copy(
        update={
            "user_id": owner,
            "timestamp": datetime(2026, 9, 11, 18, tzinfo=UTC),
        }
    )
    # Exercise both native WhatsApp CTAs and the private-app response shape.
    if command in {"view_text", "tomorrow_empty", "recommend_text", "interest_link"}:
        source = source.model_copy(
            update={"provider": "private-api", "channel": Channel.APP, "sender": str(owner)}
        )
    if command.endswith("link"):
        runtime.coordinator.itinerary_base_url = "https://example.com"
    message, _ = await runtime.coordinator.persist_message(
        source, thread_id=source.external_thread_id
    )
    peer_source = source.model_copy(
        update={
            "user_id": peer,
            "envelope_id": uuid4(),
            "external_thread_id": "peer-thread",
            "external_message_id": str(uuid4()),
            "sender": str(peer),
        }
    )
    await runtime.coordinator.persist_message(peer_source, thread_id=peer_source.external_thread_id)
    async with UnitOfWork(factory) as uow:
        trip = await uow.repo.create_trip(
            tenant,
            owner_user_id=owner,
            name="Seattle",
            starts_on=date(2026, 9, 11),
            ends_on=date(2026, 9, 14),
            timezone="America/Los_Angeles",
        )
        conversation = await uow.session.get(Conversation, message.conversation_id)
        conversation.metadata_json = {
            "active_trip_id": str(trip.id),
            "plan_clarification": "Add lunch with friends",
            "recommendation_question": {
                "trip_id": str(trip.id),
                "query": "Recommend a museum",
                "expires_at": (datetime.now(UTC) + timedelta(hours=1)).isoformat(),
            },
            "trip_interests": {}
            if command.startswith("interest")
            else {str(trip.id): {"text": "Museums, under $30"}},
        }
        old_token = await issue_grant(uow.repo, source, trip.id)
        if command == "tomorrow_plan":
            await uow.repo.create_trip_item(
                tenant,
                trip_id=trip.id,
                kind=TripItemKind.ACTIVITY,
                title="Museum visit",
                starts_at=datetime(2026, 9, 12, 17, tzinfo=UTC),
                timezone="America/Los_Angeles",
                metadata={"plan_managed": True, "plan_status": "planned"},
            )
    calls = []

    async def research(coordinator, scope, query, *, interests, run_id=None):
        calls.append((scope, query, interests))
        assert scope == (tenant, owner, trip.id)
        assert interests == "Museums, under $30"
        # Provider work must run outside a conversation lock and before consuming the answer.
        async with asyncio.timeout(2), UnitOfWork(factory) as uow:
            row = await uow.session.get(Conversation, message.conversation_id, with_for_update=True)
            assert row.metadata_json["recommendation_question"]
            if command.startswith("interest"):
                assert row.metadata_json["trip_interests"] == {}
            if fault == "changed":
                row.metadata_json = {
                    **row.metadata_json,
                    "trip_interests": {str(trip.id): {"text": "Outdoors instead"}},
                }
            if fault == "owner_changed":
                (await uow.repo.get_trip(tenant, trip.id)).owner_user_id = peer
            if fault == "trip_changed":
                await uow.repo.create_trip_item(
                    tenant,
                    trip_id=trip.id,
                    kind=TripItemKind.ACTIVITY,
                    title="Changed while searching",
                    starts_at=datetime(2026, 9, 12, 17, tzinfo=UTC),
                    ends_at=datetime(2026, 9, 12, 18, tzinfo=UTC),
                    timezone="America/Los_Angeles",
                    metadata={"plan_managed": True, "plan_status": "planned"},
                )
        if fault == "provider_crash":
            raise asyncio.CancelledError
        if command == "interest_error":
            raise ValueError("Web recommendations are not configured.")
        return {
            "options": [
                {
                    "title": "Museum",
                    "reason": "Fits your interests",
                    "kind": "activity",
                    "location": "Seattle",
                    "source_url": "https://example.com/museum",
                    "source_title": "Museum site",
                    "reservation_url": None,
                }
            ],
            "notice": "Ideas only; nothing is booked.",
        }

    monkeypatch.setattr(recommendations, "recommend", research)
    text = (
        "Museums, under $30"
        if command.startswith("interest")
        else "Recommend a museum"
        if command.startswith("recommend")
        else "What am I doing tomorrow?"
        if command.startswith("tomorrow")
        else "Show my itinerary"
    )
    source = source.model_copy(
        update={"text": text, "external_message_id": str(uuid4()), "envelope_id": uuid4()}
    )
    await runtime.coordinator.persist_message(source, thread_id=source.external_thread_id)
    before = await conversation_state(factory)
    job = await receive(
        runtime.coordinator,
        source,
        source.provider,
        source.external_message_id,
        {},
        source.external_thread_id,
    )
    work_id = UUID(job["work_id"])
    if fault in {"changed", "owner_changed", "trip_changed", "provider_crash"}:
        if fault == "provider_crash":
            with pytest.raises(asyncio.CancelledError):
                await process(runtime, tenant, work_id)
            await expire(factory, work_id)
            assert await process(runtime_for(factory, sent), tenant, work_id) == "review"
        else:
            assert await process(runtime, tenant, work_id) == (
                "completed" if fault in {"changed", "trip_changed"} else "review"
            )
        after = await conversation_state(factory)
        if fault in {"changed", "trip_changed"}:
            metadata = next(row[1] for row in after if row[0] == message.conversation_id)
            assert "recommendation_options" not in metadata
            if fault == "changed":
                assert metadata["trip_interests"][str(trip.id)]["text"] == "Outdoors instead"
                assert metadata["recommendation_question"]
        else:
            assert after == before
        async with factory() as session:
            reply = await session.scalar(select(OutboundDelivery))
            expected = (
                "preferences changed"
                if fault == "changed"
                else "itinerary changed"
                if fault == "trip_changed"
                else "interrupted"
            )
            assert expected in reply.message["text"]
            assert "whatsapp_cta" not in reply.message["metadata"]
        assert len(calls) == 1 and not sent
        return
    if fault == "reply":
        original = outbox.enqueue

        async def fail_enqueue(*args, **kwargs):
            if active_inbox.get():
                raise RuntimeError("reply enqueue failed")
            return await original(*args, **kwargs)

        with monkeypatch.context() as patch:
            patch.setattr(outbox, "enqueue", fail_enqueue)
            assert await process(runtime, tenant, work_id) == "review"
        assert await conversation_state(factory) == before
        async with UnitOfWork(factory) as uow:
            assert await grant_scope(uow.repo, old_token) == (tenant, owner, trip.id)
        assert not sent
        return
    original_answer = Runtime._trip_query_reply

    async def crash(self, *args):
        await original_answer(self, *args)
        raise asyncio.CancelledError

    with monkeypatch.context() as patch:
        patch.setattr(Runtime, "_trip_query_reply", crash)
        with pytest.raises(asyncio.CancelledError):
            await process(runtime, tenant, work_id)
    after = await conversation_state(factory)
    assert after != before
    assert [row for row in after if row[0] != message.conversation_id] == [
        row for row in before if row[0] != message.conversation_id
    ]
    metadata = next(row[1] for row in after if row[0] == message.conversation_id)
    async with UnitOfWork(factory) as uow:
        assert (await uow.session.get(InboundWork, work_id)).stage == "reply_queued"
        delivery = await uow.session.scalar(select(OutboundDelivery))
        saved_reply = delivery.message
        assert "interrupted" not in saved_reply["text"]
        if command.endswith("link"):
            cta = saved_reply["metadata"]["whatsapp_cta"]
            assert cta["display_text"] == "View my plan"
            assert f"?trip={trip.id}#" in cta["url"]
            assert await grant_scope(uow.repo, cta["url"].split("#")[1]) == (tenant, owner, trip.id)
            assert "https://example.com/itinerary" not in saved_reply["text"]
        else:
            assert "whatsapp_cta" not in saved_reply["metadata"]
            assert await grant_scope(uow.repo, old_token) == (tenant, owner, trip.id)
        if command.startswith(("recommend", "interest")):
            if command == "interest_error":
                assert "not configured" in saved_reply["text"]
                assert "recommendation_options" not in metadata
            else:
                assert "Museum" in saved_reply["text"]
                assert metadata["recommendation_options"]["options"][0]["title"] == "Museum"
                assert metadata["recommendation_options"]["trip_id"] == str(trip.id)
        if command.startswith("interest"):
            assert metadata["trip_interests"][str(trip.id)]["text"] == text
            assert metadata["recommendation_question"] is None
        if command == "tomorrow_plan":
            assert "Museum visit" in saved_reply["text"]
        if command == "tomorrow_empty":
            assert "No dated plans for tomorrow (2026-09-12)" in saved_reply["text"]
        assert len(list(await uow.session.scalars(select(TripItem)))) == (
            command == "tomorrow_plan"
        )
    await expire(factory, work_id)
    restarted = runtime_for(factory, sent)
    assert await process(restarted, tenant, work_id) == "completed"
    assert await conversation_state(factory) == after
    assert len(calls) == int(command.startswith(("recommend", "interest")))
    alias = await receive(
        restarted.coordinator, source, source.provider, str(uuid4()), {}, source.external_thread_id
    )
    assert alias["work_id"] == str(work_id)
    await outbox.drain_once(factory, restarted.channel_registry, tenant)
    await outbox.drain_once(factory, restarted.channel_registry, tenant)
    async with factory() as session:
        replies = list(await session.scalars(select(OutboundDelivery)))
        assert len(replies) == 1 and replies[0].message == saved_reply
    assert len(sent) == int(source.channel is Channel.WHATSAPP)
