"""Durable Agent Lab coverage; skipped when the required Postgres is absent."""

import asyncio
from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select
from tests.integration.test_postgres_persistence import engine, pytestmark  # noqa: F401

from vayca_agent.db.models import (
    AgentRun,
    ChannelIdentity,
    Conversation,
    ModelCall,
    OutboundDelivery,
)
from vayca_agent.db.repositories import TenantScopeError
from vayca_agent.db.session import create_session_factory
from vayca_agent.domain.enums import Channel
from vayca_agent.domain.messages import IncomingEnvelope
from vayca_agent.services.agent_lab import LAB_TENANT_ID, AgentLab
from vayca_agent.services.coordinator import ApplicationCoordinator
from vayca_agent.services.inbox import process
from vayca_agent.services.runtime import Runtime


@pytest.mark.asyncio
async def test_scenario_catalog_explains_actual_script_and_checks(engine):  # noqa: F811
    factory = create_session_factory(engine)
    lab = AgentLab(Runtime(ApplicationCoordinator(factory), graph=None))
    catalog = await lab.list_suites()
    for suite in catalog["suites"]:
        source = {case.case_id: case for case in lab._eval_cases(suite["suite_id"])}
        for case in suite["cases"]:
            assert case["turns"] == list(source[case["case_id"]].turns)
            assert case["expected"] == source[case["case_id"]].expected
            assert case["family_id"]
            assert case["source"] == "synthetic"


@pytest.mark.asyncio
async def test_mock_trip_intake_is_durable_scoped_and_model_free(engine):  # noqa: F811
    factory = create_session_factory(engine)
    runtime = Runtime(ApplicationCoordinator(factory), graph=None)
    lab = AgentLab(runtime)
    session = await lab.create_session()
    session_id = UUID(session["session_id"])

    async def send(text: str) -> dict:
        queued = await lab.send_message(session_id, text)
        assert await process(runtime, LAB_TENANT_ID, UUID(queued["work_id"])) == "completed"
        return await lab.view(session_id)

    first = await send("Plan my trip")
    second = await send("Paris")
    final = await send("October 1-7, 2026")

    assert [item["question_key"] for item in final["transcript"] if item["question_key"]] == [
        "destination",
        "dates",
    ]
    assert second["final_state"]["pending_question"] == "dates"
    assert final["final_state"]["trip_created"] is True
    assert final["final_state"]["destination"] == "Paris"
    assert final["final_state"]["starts_on"] == "2026-10-01"
    assert final["final_state"]["ends_on"] == "2026-10-07"
    assert len(final["runs"]) == 3
    assert all(run["model_calls"] == 0 for run in final["runs"])
    assert first["mode"] == "mock"

    reset = await lab.reset_session(session_id)
    reset_view = await lab.view(UUID(reset["session_id"]))
    assert reset["session_id"] != str(session_id)
    assert reset_view["transcript"] == []
    assert reset_view["final_state"]["trip_created"] is False


@pytest.mark.asyncio
async def test_mock_webhook_uses_the_durable_inbox_without_whatsapp(engine):  # noqa: F811
    factory = create_session_factory(engine)
    runtime = Runtime(ApplicationCoordinator(factory), graph=None)
    lab = AgentLab(runtime)
    session = await lab.create_session(
        "mock", transport="mock-webhook", mock_sender="mock:+15550000001"
    )
    session_id = UUID(session["session_id"])

    queued = await lab.send_mock_webhook(
        session_id,
        sender="mock:+15550000001",
        text="Plan my trip",
        message_id="mock-message-1",
        timestamp=datetime(2026, 9, 16, tzinfo=UTC),
    )

    assert queued["worker_trigger"]["status"] == "inline_evaluation"
    assert (
        await process(runtime, LAB_TENANT_ID, UUID(queued["work_id"]), evaluation_inline=True)
        == "completed"
    )
    view = await lab.view(session_id)

    assert view["transport"] == "mock-webhook"
    assert view["mock_sender"] == "mock:+15550000001"
    assert view["transcript"][0]["transport"] == "mock-webhook"

    duplicate = await lab.send_mock_webhook(
        session_id,
        sender="mock:+15550000001",
        text="Plan my trip",
        message_id="mock-message-1",
        timestamp=datetime(2026, 9, 16, tzinfo=UTC),
    )
    assert duplicate["status"] == "completed"
    assert duplicate["work_id"] == queued["work_id"]

    reset = await lab.reset_session(session_id)
    assert reset["transport"] == "mock-webhook"
    assert reset["mock_sender"] == "mock:+15550000001"
    reset_id = UUID(reset["session_id"])
    reset_message = await lab.send_mock_webhook(
        reset_id,
        sender="mock:+15550000001",
        text="Plan my trip",
        message_id="mock-message-after-reset",
        timestamp=datetime(2026, 9, 16, tzinfo=UTC),
    )
    assert reset_message["session_id"] == str(reset_id)

    reset_again, reset_retry = await asyncio.gather(
        lab.reset_session(reset_id), lab.reset_session(reset_id)
    )
    assert reset_again["session_id"] == reset_retry["session_id"]
    assert reset_again["transport"] == "mock-webhook"
    original_retry = await lab.reset_session(session_id)
    assert original_retry["session_id"] == reset["session_id"]


@pytest.mark.asyncio
async def test_whatsapp_session_rejects_legacy_plus_alias_owned_by_another_user(engine):  # noqa: F811
    factory = create_session_factory(engine)
    runtime = Runtime(ApplicationCoordinator(factory), graph=None)
    lab = AgentLab(runtime)
    sender = "15550000002"
    session_id = UUID(
        (await lab.create_session("mock", transport="mock-webhook", mock_sender=sender))[
            "session_id"
        ]
    )
    other_user = uuid4()

    async with runtime.coordinator._unit_of_work() as uow:
        await uow.repo.get_or_create_user(
            LAB_TENANT_ID,
            user_id=other_user,
            display_name="Other synthetic traveler",
        )
        uow.session.add(
            ChannelIdentity(
                id=uuid4(),
                tenant_id=LAB_TENANT_ID,
                provider="whatsapp",
                channel=Channel.WHATSAPP,
                external_identity=f"+{sender}",
                user_id=other_user,
            )
        )

    with pytest.raises(TenantScopeError, match="already bound"):
        await lab.configure_whatsapp_session(session_id, sender)


@pytest.mark.asyncio
async def test_whatsapp_reset_preserves_signed_ingress_binding(engine):  # noqa: F811
    factory = create_session_factory(engine)
    runtime = Runtime(ApplicationCoordinator(factory), graph=None)
    lab = AgentLab(runtime)
    sender = "15550000003"
    session_id = UUID(
        (await lab.create_session("mock", transport="mock-webhook", mock_sender=sender))[
            "session_id"
        ]
    )
    await lab.configure_whatsapp_session(session_id, sender)

    reset = await lab.reset_session(session_id)
    reset_id = UUID(reset["session_id"])
    assert reset_id != session_id
    assert reset["transport"] == "mock-webhook"
    with pytest.raises(ValueError, match="signed webhook ingress"):
        await lab.send_message(reset_id, "Plan my trip")

    async with factory() as session:
        conversation = await session.get(Conversation, reset_id)
        identity = await session.scalar(
            select(ChannelIdentity).where(ChannelIdentity.id == conversation.channel_identity_id)
        )
    assert conversation.provider == "whatsapp"
    assert conversation.channel is Channel.WHATSAPP
    assert conversation.external_thread_id == sender
    assert identity.user_id == lab._user_id(reset_id)


@pytest.mark.asyncio
async def test_whatsapp_view_keeps_owner_scoped_graph_delivery(engine):  # noqa: F811
    factory = create_session_factory(engine)
    runtime = Runtime(ApplicationCoordinator(factory), graph=None)
    lab = AgentLab(runtime)
    sender = "15550000004"
    session_id = UUID(
        (await lab.create_session("mock", transport="mock-webhook", mock_sender=sender))[
            "session_id"
        ]
    )
    await lab.configure_whatsapp_session(session_id, sender)
    user_id = lab._user_id(session_id)

    async with runtime.coordinator._unit_of_work() as uow:
        now = datetime.now(UTC)
        uow.session.add(
            OutboundDelivery(
                id=uuid4(),
                tenant_id=LAB_TENANT_ID,
                user_id=user_id,
                provider="whatsapp",
                dedupe_key="graph-scoped-delivery",
                message={"thread_id": "scoped:graph", "text": "Graph reply"},
                status="accepted",
                attempts=1,
                available_at=now,
                expires_at=now,
                external_message_id="graph-scoped-provider-id",
            )
        )

    view = await lab.view(session_id)
    assert any(delivery["status"] == "accepted" for delivery in view["deliveries"])


@pytest.mark.asyncio
async def test_reset_and_signed_webhook_do_not_deadlock(engine):  # noqa: F811
    factory = create_session_factory(engine)
    runtime = Runtime(ApplicationCoordinator(factory), graph=None)
    lab = AgentLab(runtime)
    sender = "15550000006"
    session_id = UUID(
        (await lab.create_session("mock", transport="mock-webhook", mock_sender=sender))[
            "session_id"
        ]
    )
    await lab.configure_whatsapp_session(session_id, sender)

    envelope = IncomingEnvelope(
        tenant_id=LAB_TENANT_ID,
        user_id=lab._user_id(session_id),
        channel=Channel.WHATSAPP,
        provider="whatsapp",
        external_message_id="concurrent-reset-webhook",
        external_thread_id=sender,
        sender=sender,
        text="Plan my trip",
        timestamp=datetime.now(UTC),
    )
    reset_result, webhook_result = await asyncio.wait_for(
        asyncio.gather(
            lab.reset_session(session_id),
            runtime.coordinator.persist_message(envelope, thread_id=sender),
            return_exceptions=True,
        ),
        timeout=5,
    )

    assert isinstance(reset_result, dict)
    assert isinstance(webhook_result, tuple) or isinstance(webhook_result, TenantScopeError)


@pytest.mark.asyncio
async def test_reset_conversation_cannot_be_selected_by_explicit_id(engine):  # noqa: F811
    factory = create_session_factory(engine)
    runtime = Runtime(ApplicationCoordinator(factory), graph=None)
    lab = AgentLab(runtime)
    sender = "15550000005"
    session_id = UUID(
        (await lab.create_session("mock", transport="mock-webhook", mock_sender=sender))[
            "session_id"
        ]
    )
    await lab.configure_whatsapp_session(session_id, sender)
    replacement = await lab.reset_session(session_id)
    assert replacement["session_id"] != str(session_id)

    async with runtime.coordinator._unit_of_work() as uow:
        assert (
            await uow.repo.find_conversation_for_message(
                LAB_TENANT_ID,
                owner_user_id=lab._user_id(session_id),
                provider="whatsapp",
                channel=Channel.WHATSAPP,
                conversation_id=session_id,
            )
            is None
        )

    envelope = IncomingEnvelope(
        tenant_id=LAB_TENANT_ID,
        user_id=lab._user_id(session_id),
        channel=Channel.WHATSAPP,
        provider="whatsapp",
        external_message_id="stale-explicit-conversation",
        external_thread_id=sender,
        sender="fixture-sender",
        text="Plan my trip",
        timestamp=datetime.now(UTC),
        metadata={"conversation_id": str(session_id)},
    )
    with pytest.raises(TenantScopeError, match="conversation is not in user scope"):
        await runtime.coordinator.persist_message(envelope, thread_id=sender)


@pytest.mark.asyncio
async def test_mock_webhook_builds_an_open_time_draft_without_live_dependencies(engine):  # noqa: F811
    factory = create_session_factory(engine)
    runtime = Runtime(ApplicationCoordinator(factory), graph=None)
    lab = AgentLab(runtime)
    sender = "mock:+15550000001"
    session_id = UUID(
        (await lab.create_session("mock", transport="mock-webhook", mock_sender=sender))[
            "session_id"
        ]
    )

    async def send(text: str, index: int) -> dict:
        queued = await lab.send_mock_webhook(
            session_id,
            sender=sender,
            text=text,
            message_id=f"mock-full-flow-{index}",
            timestamp=datetime(2026, 9, 16, index, 0, tzinfo=UTC),
        )
        assert (
            await process(runtime, LAB_TENANT_ID, UUID(queued["work_id"]), evaluation_inline=True)
            == "completed"
        )
        return await lab.view(session_id)

    for index, text in enumerate(
        (
            "Plan my trip",
            "Paris",
            "October 1-7, 2026",
            "Mostly famous sights",
            "3 · Balanced",
            "Culture & history",
            "Skip meal stops",
            "Walking",
            "No must-sees",
            "Surprise me",
            "Mix nearby clusters",
            "Up to 20 minutes",
            "For longer gaps",
            "A few nearby areas",
            "No shopping planned",
            "Keep it here",
            "Build my draft",
        )
    ):
        final = await send(text, index)

    assert final["final_state"]["trip_created"] is True
    assert isinstance(final["final_state"]["itinerary"], dict)
    assert final["final_state"]["itinerary"]["planned_count"] == 0
    assert all(run["model_calls"] == 0 for run in final["runs"])
    assert "Synthetic offline draft" in final["transcript"][-1]["text"]


@pytest.mark.asyncio
async def test_luna_review_is_durable_idempotent_and_does_not_mutate_itinerary(engine):  # noqa: F811
    factory = create_session_factory(engine)
    runtime = Runtime(ApplicationCoordinator(factory), graph=None)
    lab = AgentLab(runtime)
    session_id = UUID(
        (
            await lab.create_session(
                "mock", transport="mock-webhook", mock_sender="mock:+15550000001"
            )
        )["session_id"]
    )
    before = await lab.view(session_id)
    review = {
        "idempotency_key": "test-luna-review",
        "itinerary_fingerprint": before["consumer_review"]["itinerary_fingerprint"],
        "model": "gpt-5.6-luna",
        "status": "unavailable",
        "summary": "No itinerary was available to review.",
        "suggestions": [],
        "reason": "itinerary_not_available",
    }

    recorded = await lab.record_luna_consumer_review(session_id, review)
    replayed = await lab.record_luna_consumer_review(session_id, review)
    for index in range(21):
        await lab.record_luna_consumer_review(
            session_id,
            {**review, "idempotency_key": f"daily-luna-extra-{index}"},
        )
    replayed_after_history = await lab.record_luna_consumer_review(session_id, review)
    after = await lab.view(session_id)

    fresh_session_id = UUID(
        (
            await lab.create_session(
                "mock", transport="mock-webhook", mock_sender="mock:+15550000001"
            )
        )["session_id"]
    )
    fresh_replay = await lab.record_luna_consumer_review(fresh_session_id, review)
    fresh_after = await lab.view(fresh_session_id)

    assert recorded["status"] == "recorded"
    assert replayed["status"] == "replayed"
    assert replayed_after_history["status"] == "replayed"
    assert fresh_replay["status"] == "replayed"
    with pytest.raises(ValueError, match="different review payload"):
        await lab.record_luna_consumer_review(
            session_id,
            {**review, "summary": "This payload must not replace the original result."},
        )
    assert after["consumer_review"]["luna"]["status"] == "unavailable"
    assert after["consumer_review"]["luna"]["reason"] == "itinerary_not_available"
    assert fresh_after["consumer_review"]["luna"]["reason"] == "itinerary_not_available"
    assert after["final_state"] == before["final_state"]


@pytest.mark.asyncio
async def test_daily_live_budget_blocks_after_recorded_model_cost(engine):  # noqa: F811
    factory = create_session_factory(engine)
    runtime = Runtime(ApplicationCoordinator(factory), graph=None)
    lab = AgentLab(runtime, daily_model_budget_usd=Decimal("1.00"))
    session = await lab.create_session()
    session_id = UUID(session["session_id"])
    user_id = lab._user_id(session_id)

    async with runtime.coordinator._unit_of_work() as uow:
        run = AgentRun(
            tenant_id=LAB_TENANT_ID,
            user_id=user_id,
            conversation_id=session_id,
            task_type="agent_lab",
        )
        uow.session.add(run)
        await uow.session.flush()
        uow.session.add(
            ModelCall(
                tenant_id=LAB_TENANT_ID,
                run_id=run.id,
                provider="openai",
                model="gpt-test",
                model_tier="fast",
                task_type="agent_lab",
                requested_at=datetime.now(UTC),
                estimated_cost=Decimal("1.01"),
            )
        )

    budget = await lab.daily_model_budget()
    assert budget["blocked"] is True
    assert Decimal(str(budget["used_usd"])) == Decimal("1.01000000")
    with pytest.raises(ValueError, match="budget is exhausted"):
        await lab._enforce_live_budget()
