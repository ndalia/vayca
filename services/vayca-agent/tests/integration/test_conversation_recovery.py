"""Conversation state and its actionable reply must survive together."""

import asyncio
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select
from tests.integration.test_channel_linking import envelope, setup
from tests.integration.test_inbox import expire, runtime_for
from tests.integration.test_postgres_persistence import engine, pytestmark  # noqa: F401

from vayca_agent.db.models import (
    AuditLog,
    Conversation,
    InboundWork,
    OutboundDelivery,
    Preference,
    User,
)
from vayca_agent.db.session import UnitOfWork, active_inbox
from vayca_agent.domain.enums import Channel
from vayca_agent.services import outbox
from vayca_agent.services.conversation_learning import MemorySuggestion
from vayca_agent.services.inbox import process, receive
from vayca_agent.services.plan_conversation import DraftPlan, Proposal
from vayca_agent.services.runtime import Runtime


async def business_state(factory, owner, peer):
    async with factory() as session:
        conversation = await session.scalar(
            select(Conversation).where(Conversation.owner_user_id == owner)
        )
        preferences = list(await session.scalars(select(Preference).order_by(Preference.id)))
        audits = list(
            await session.scalars(
                select(AuditLog)
                .where(
                    AuditLog.event_type.in_(
                        ["agent.memory_saved", "agent.memory_rejected", "agent.feedback"]
                    )
                )
                .order_by(AuditLog.id)
            )
        )
        return {
            "metadata": conversation.metadata_json,
            "home": (await session.get(User, owner)).home_airport,
            "preferences": [(row.user_id, row.preference_key, row.value) for row in preferences],
            "audits": [(row.id, row.event_type) for row in audits],
            "peer_home": (await session.get(User, peer)).home_airport,
        }


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "command",
    [
        "seat",
        "forget_home",
        "stop",
        "flow",
        "feedback",
        "memory_yes",
        "memory_no",
        "learn",
        "plan",
        "clarify",
        "recommend",
        "trip_question",
        "greeting",
        "greeting_flow",
        "greeting_private",
    ],
)
@pytest.mark.parametrize("fail_reply", [False, True])
async def test_conversation_command_commits_reply_or_rolls_back(
    engine,  # noqa: F811
    monkeypatch,
    command,
    fail_reply,
):
    factory, tenant, _, owner, peer = await setup(engine)
    sent, calls = [], []
    runtime = runtime_for(factory, sent)
    source = envelope(tenant, "").model_copy(update={"user_id": owner})
    if command not in {"flow", "greeting", "greeting_flow"}:
        source = source.model_copy(
            update={"provider": "private-api", "channel": Channel.APP, "sender": str(owner)}
        )
    if command in {"greeting_flow", "greeting_private"}:
        runtime.coordinator.onboarding_flow_id = "test-flow-id"
    await runtime.coordinator.persist_message(source, thread_id=source.external_thread_id)
    choice_id = str(uuid4())
    async with UnitOfWork(factory) as uow:
        trip = await uow.repo.create_trip(
            tenant,
            owner_user_id=owner,
            name="Seattle",
            starts_on=date(2026, 9, 12),
            ends_on=date(2026, 9, 13),
        )
        conversation = await uow.session.scalar(select(Conversation))
        conversation.metadata_json = {
            "active_trip_id": str(trip.id),
            "reminders_opt_in": True,
            "reminder_delivery_enabled": True,
            "home_base_confirmed": True,
            "onboarding_flow_token": "test-flow",
            "onboarding_flow_expires_at": (datetime.now(UTC) + timedelta(hours=1)).isoformat(),
            "pending_memory": {
                "id": choice_id,
                "key": "seat_preference",
                "value": "aisle",
                "expires_at": (datetime.now(UTC) + timedelta(hours=1)).isoformat(),
            },
        }
        if command == "trip_question":
            conversation.metadata_json = {
                key: value
                for key, value in conversation.metadata_json.items()
                if key != "active_trip_id"
            }
            await uow.repo.create_trip(
                tenant,
                owner_user_id=owner,
                name="Another trip",
                starts_on=date(2026, 10, 12),
                ends_on=date(2026, 10, 13),
            )
        (await uow.repo.get_user(tenant, owner)).home_airport = "SEA"
        (await uow.repo.get_user(tenant, peer)).home_airport = "STL"
        await uow.repo.set_preference(
            tenant,
            user_id=owner,
            preference_key="home_airport",
            value={"text": "SEA"},
            source="user_explicit",
        )
        await uow.repo.set_preference(
            tenant,
            user_id=peer,
            preference_key="seat_preference",
            value={"text": "window"},
            source="user_explicit",
        )
    before = await business_state(factory, owner, peer)
    text = {
        "seat": "I prefer aisle seats",
        "forget_home": "forget my home airport",
        "stop": "stop reminders",
        "flow": "",
        "feedback": "helpful",
        "memory_yes": "",
        "memory_no": "",
        "learn": "I always pick the aisle so I can get up",
        "plan": "Add lunch with friends",
        "clarify": "Move lunch",
        "recommend": "What should I do?",
        "trip_question": "Add lunch with friends",
        "greeting": "Hi Vayca",
        "greeting_flow": "Hi Vayca",
        "greeting_private": "Hi Vayca",
    }[command]
    metadata = {}
    if command.startswith("memory_"):
        metadata["interactive_reply_id"] = (
            f"vayca:memory:{choice_id}:{'yes' if command == 'memory_yes' else 'no'}"
        )
    if command == "flow":
        metadata["flow_response"] = {
            "form": "vayca_onboarding_v1",
            "flow_token": "test-flow",
            "travel_interests": "food and museums",
            "travel_pace": "balanced",
            "home_airport": "SFO",
            "reminders": "no",
        }

    async def model_reply(messages):
        calls.append(messages)
        parsed = (
            MemorySuggestion(key="seat_preference", value="aisle", quote=text)
            if command == "learn"
            else Proposal(
                action="clarify" if command == "clarify" else "add",
                question="Which lunch should I move?",
                item_id=None,
                plan=None
                if command == "clarify"
                else DraftPlan(
                    title="Lunch with friends",
                    kind="dining",
                    status="planned",
                    location="Seattle",
                    local_date="2026-09-12",
                    local_time="13:00",
                    duration_minutes=60,
                    timezone="America/Los_Angeles",
                    note="",
                ),
            )
        )
        return {"parsed": parsed}

    model = SimpleNamespace(
        with_structured_output=lambda *args, **kwargs: SimpleNamespace(ainvoke=model_reply)
    )
    runtime.coordinator.planning_model = model
    runtime.coordinator.learning_model = model
    source = source.model_copy(
        update={
            "text": text,
            "metadata": metadata,
            "external_message_id": str(uuid4()),
            "envelope_id": uuid4(),
        }
    )
    result = await receive(
        runtime.coordinator,
        source,
        source.provider,
        source.external_message_id,
        {},
        source.external_thread_id,
    )
    work_id = UUID(result["work_id"])
    if fail_reply:
        original = outbox.enqueue

        async def unavailable(*args, **kwargs):
            if active_inbox.get() is not None:
                raise RuntimeError("test acknowledgement failure")
            return await original(*args, **kwargs)

        with monkeypatch.context() as patch:
            patch.setattr(outbox, "enqueue", unavailable)
            assert await process(runtime, tenant, work_id) == "review"
        assert await business_state(factory, owner, peer) == before
        return
    original = Runtime._trip_query_reply

    async def crash(self, *args):
        await original(self, *args)
        raise asyncio.CancelledError

    with monkeypatch.context() as patch:
        patch.setattr(Runtime, "_trip_query_reply", crash)
        with pytest.raises(asyncio.CancelledError):
            await process(runtime, tenant, work_id)
    after = await business_state(factory, owner, peer)
    assert after != before
    assert after["peer_home"] == "STL"
    owned_preferences = {key: value for user, key, value in after["preferences"] if user == owner}
    if command in {"seat", "memory_yes"}:
        assert owned_preferences["seat_preference"]["text"] == "aisle"
    if command == "memory_no":
        assert "seat_preference" not in owned_preferences
    if command == "learn":
        assert after["metadata"]["pending_memory"]["value"] == "aisle"
        assert "seat_preference" not in owned_preferences
    if command == "plan":
        assert after["metadata"]["pending_plan"]["plan"]["title"] == "Lunch with friends"
    if command in {"clarify", "trip_question"}:
        assert after["metadata"]["plan_clarification"] == text
    if command == "recommend":
        assert after["metadata"]["itinerary_question"]["query"] == text
    if command == "feedback":
        assert [kind for _, kind in after["audits"]].count("agent.feedback") == 1
    assert [row for row in after["preferences"] if row[0] == peer] == [
        row for row in before["preferences"] if row[0] == peer
    ]
    async with factory() as session:
        assert (await session.get(InboundWork, work_id)).stage == "reply_queued"
        delivery = await session.scalar(select(OutboundDelivery))
        assert delivery is not None and "interrupted" not in delivery.message["text"]
        if command.startswith("greeting"):
            assert "Hi, I'm Vayca" in delivery.message["text"]
            if command == "greeting_flow":
                flow = delivery.message["metadata"]["whatsapp_flow"]
                assert flow["id"] == "test-flow-id"
                assert flow["token"] == after["metadata"]["onboarding_flow_token"]
                assert not after["metadata"].get("home_base_asked")
                assert not after["metadata"].get("awaiting_home_base")
            else:
                assert "What's your home airport" in delivery.message["text"]
                assert after["metadata"]["home_base_prompt_source"] == source.external_message_id
                assert after["metadata"]["awaiting_home_base"]
                assert "whatsapp_flow" not in delivery.message["metadata"]
        if command in {"plan", "learn"}:
            choices = delivery.message["metadata"]["whatsapp_choices"]
            pending = after["metadata"]["pending_plan" if command == "plan" else "pending_memory"]
            assert len(choices) == 2 and all(pending["id"] in choice["id"] for choice in choices)
        if command in {"memory_yes", "memory_no"}:
            assert after["metadata"]["pending_memory"] is None
        if command == "trip_question":
            assert len(delivery.message["metadata"]["whatsapp_choices"]) == 2
        if command == "forget_home":
            assert after["home"] is None
            assert "home_airport" not in owned_preferences
        if command in {"stop", "flow"}:
            assert (
                not after["metadata"]["reminders_opt_in"]
                and not after["metadata"]["reminder_delivery_enabled"]
            )
        if command == "flow":
            assert after["home"] == "SFO" and "onboarding_flow_token" not in after["metadata"]
    await expire(factory, work_id)
    restarted = runtime_for(factory, sent)
    assert await process(restarted, tenant, work_id) == "completed"
    assert await business_state(factory, owner, peer) == after
    assert len(calls) == (1 if command in {"plan", "learn", "clarify"} else 0)
    await outbox.drain_once(factory, restarted.channel_registry, tenant)
    await outbox.drain_once(factory, restarted.channel_registry, tenant)
    assert len(sent) == (1 if command in {"flow", "greeting", "greeting_flow"} else 0)
