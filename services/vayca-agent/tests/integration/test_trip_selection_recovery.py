"""Trip context changes only with the reply that used the selection."""

import asyncio
from datetime import date
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select
from tests.integration.test_channel_linking import envelope, setup
from tests.integration.test_inbox import expire, runtime_for
from tests.integration.test_postgres_persistence import engine, pytestmark  # noqa: F401

from vayca_agent.db.models import Conversation, InboundWork, OutboundDelivery
from vayca_agent.db.repositories import Repository
from vayca_agent.db.session import UnitOfWork, active_inbox
from vayca_agent.domain.enums import Channel, TripItemKind
from vayca_agent.services import outbox
from vayca_agent.services.coordinator import ApplicationCoordinator
from vayca_agent.services.inbox import process, receive
from vayca_agent.services.plan_conversation import DraftPlan, Proposal
from vayca_agent.services.runtime import Runtime


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "mode,workflow,fault",
    [
        (mode, workflow, fault)
        for mode in ("button", "number", "clue")
        for workflow in ("weather", "plan")
        for fault in ("prepared", "reply", "committed")
    ]
    + [
        ("button", workflow, fault)
        for workflow in ("weather", "plan")
        for fault in ("changed", "owner_changed")
    ],
)
async def test_selection_reply_is_atomic(engine, monkeypatch, mode, workflow, fault):  # noqa: F811
    factory, tenant, _, owner, peer = await setup(engine)
    runtime = runtime_for(factory, sent := [])
    source = envelope(tenant, "").model_copy(update={"user_id": owner})
    if workflow == "plan":
        source = source.model_copy(
            update={"channel": Channel.APP, "provider": "private-api", "sender": str(owner)}
        )
    message, _ = await runtime.coordinator.persist_message(
        source, thread_id=source.external_thread_id
    )
    async with UnitOfWork(factory) as uow:
        target = await uow.repo.create_trip(
            tenant,
            owner_user_id=owner,
            name="Seattle",
            starts_on=date(2026, 9, 10),
            ends_on=date(2026, 9, 12),
        )
        previous = await uow.repo.create_trip(
            tenant,
            owner_user_id=owner,
            name="St Louis",
            starts_on=date(2026, 10, 10),
            ends_on=date(2026, 10, 12),
        )
        await uow.repo.create_trip_item(
            tenant,
            trip_id=target.id,
            kind=TripItemKind.FLIGHT,
            title="DL123",
            metadata={"departure_airport": "SEA", "arrival_airport": "SFO"},
        )
        row = await uow.session.get(Conversation, message.conversation_id)
        row.metadata_json = {
            "active_trip_id": str(previous.id),
            **(
                {"plan_clarification": "Add lunch with friends"}
                if mode == "button" and workflow == "plan"
                else {}
            ),
        }
    text = {
        ("button", "weather"): "weather when I go",
        ("number", "weather"): "weather for my first trip",
        ("clue", "weather"): "weather for my Seattle trip",
        ("button", "plan"): "Seattle",
        ("number", "plan"): "Add lunch to my first trip",
        ("clue", "plan"): "Add lunch to my Seattle trip",
    }[mode, workflow]
    source = source.model_copy(
        update={
            "text": text,
            "external_message_id": str(uuid4()),
            "envelope_id": uuid4(),
            "metadata": {"interactive_reply_id": f"vayca:trip:{target.id}"}
            if mode == "button"
            else {},
        }
    )
    await runtime.coordinator.persist_message(source, thread_id=source.external_thread_id)

    async def state():
        async with factory() as session:
            row = await session.get(Conversation, message.conversation_id)
            return row.metadata_json, row.updated_at

    before = await state()
    calls = []

    async def during_provider():
        async with asyncio.timeout(2), UnitOfWork(factory) as uow:
            row = await uow.session.get(Conversation, message.conversation_id, with_for_update=True)
            assert row.metadata_json["active_trip_id"] == str(previous.id)
            if fault == "changed":
                row.metadata_json = {**row.metadata_json, "active_trip_id": None}
            elif fault == "owner_changed":
                (await uow.repo.get_trip(tenant, target.id)).owner_user_id = peer

    async def weather(self, text, trip):
        calls.append(trip["trip"]["id"])
        assert calls[-1] == str(target.id)
        await during_provider()
        return "Weather for Seattle: test forecast."

    async def model(messages):
        calls.append(messages)
        assert str(target.id) in messages[-1][1]
        await during_provider()
        return {
            "parsed": Proposal(
                action="add",
                plan=DraftPlan(
                    title="Lunch with friends",
                    kind="dining",
                    status="planned",
                    location="Seattle",
                    local_date="2026-09-11",
                    local_time="13:00",
                    duration_minutes=60,
                    timezone="America/Los_Angeles",
                    note="",
                ),
            )
        }

    monkeypatch.setattr(Runtime, "_weather_reply", weather)
    runtime.coordinator.planning_model = SimpleNamespace(
        with_structured_output=lambda *args, **kwargs: SimpleNamespace(ainvoke=model)
    )
    job = await receive(
        runtime.coordinator,
        source,
        source.provider,
        source.external_message_id,
        {},
        source.external_thread_id,
    )
    work_id = UUID(job["work_id"])
    if fault == "prepared":
        original = ApplicationCoordinator.get_query_trip

        async def crash(self, *args):
            result = await original(self, *args)
            assert result["trip"]["id"] == str(target.id)
            raise asyncio.CancelledError

        with monkeypatch.context() as patch:
            patch.setattr(ApplicationCoordinator, "get_query_trip", crash)
            with pytest.raises(asyncio.CancelledError):
                await process(runtime, tenant, work_id)
        assert await state() == before
        await expire(factory, work_id)
        assert await process(runtime_for(factory, sent), tenant, work_id) == "review"
    elif fault == "reply":
        original_insert = Repository._insert_idempotent

        async def fail_insert(self, model, *args, **kwargs):
            if model is OutboundDelivery and active_inbox.get():
                raise RuntimeError("fail after applying selected trip but before reply commit")
            return await original_insert(self, model, *args, **kwargs)

        with monkeypatch.context() as patch:
            patch.setattr(Repository, "_insert_idempotent", fail_insert)
            assert await process(runtime, tenant, work_id) == "review"
    elif fault == "committed":
        original_process = Runtime._process_inbox_message

        async def after_commit(self, *args):
            await original_process(self, *args)
            raise asyncio.CancelledError

        with monkeypatch.context() as patch:
            patch.setattr(Runtime, "_process_inbox_message", after_commit)
            with pytest.raises(asyncio.CancelledError):
                await process(runtime, tenant, work_id)
        after = await state()
        assert after[0]["active_trip_id"] == str(target.id)
        if workflow == "plan":
            assert after[0]["pending_plan"]["trip_id"] == str(target.id)
        await expire(factory, work_id)
        assert await process(runtime_for(factory, sent), tenant, work_id) == "completed"
        assert await state() == after
    else:
        assert await process(runtime, tenant, work_id) == "review"
    async with factory() as session:
        work = await session.get(InboundWork, work_id)
        assert work.result["trip_selection"] == {
            "conversation_id": str(message.conversation_id),
            "trip_id": str(target.id),
            "previous_trip_id": str(previous.id),
        }
        replies = list(await session.scalars(select(OutboundDelivery)))
        assert len(replies) == 1
        if fault == "committed":
            assert "interrupted" not in replies[0].message["text"]
        else:
            assert "interrupted" in replies[0].message["text"]
            if fault == "changed":
                assert (await state())[0] == {**before[0], "active_trip_id": None}
            else:
                assert await state() == before
    assert len(calls) == (0 if fault == "prepared" else 1)
    alias = await receive(
        runtime.coordinator, source, source.provider, str(uuid4()), {}, source.external_thread_id
    )
    assert alias["work_id"] == str(work_id)
    await outbox.drain_once(factory, runtime.channel_registry, tenant)
    await outbox.drain_once(factory, runtime.channel_registry, tenant)
    assert len(sent) == int(workflow == "weather")
    if fault == "committed":
        # A later unqualified question uses the trip selected by the delivered response.
        followup = await runtime.coordinator.get_query_trip(
            source.model_copy(update={"text": "weather when I go", "metadata": {}})
        )
        assert followup["trip"]["id"] == str(target.id)
