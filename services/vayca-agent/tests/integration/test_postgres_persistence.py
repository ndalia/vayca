import os
from datetime import UTC, date, datetime
from decimal import Decimal
from uuid import uuid4

import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine

from vayca_agent.channels.console import ConsoleChannelAdapter
from vayca_agent.channels.registry import ChannelRegistry
from vayca_agent.db.models import Base, Conversation
from vayca_agent.db.repositories import ApprovalAlreadyResolvedError, Repository, TenantScopeError
from vayca_agent.db.session import UnitOfWork, create_engine, create_session_factory
from vayca_agent.domain.enums import (
    ActionType,
    ApprovalStatus,
    Channel,
    EventProcessingStatus,
    ExecutionStatus,
    TripItemKind,
)
from vayca_agent.domain.messages import IncomingEnvelope, MessageAttachment
from vayca_agent.services.coordinator import ApplicationCoordinator
from vayca_agent.services.reservation_extractor import (
    ReservationDocumentExtraction,
    ReservationExtraction,
)
from vayca_agent.services.runtime import Runtime

TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(
    not TEST_DATABASE_URL,
    reason="TEST_DATABASE_URL is required for PostgreSQL persistence tests",
)


@pytest_asyncio.fixture
async def engine() -> AsyncEngine:
    assert TEST_DATABASE_URL is not None
    value = create_engine(TEST_DATABASE_URL)
    async with value.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    yield value
    async with value.begin() as connection:
        await connection.run_sync(Base.metadata.drop_all)
    await value.dispose()


@pytest.mark.asyncio
async def test_conversation_learning_confirmation_isolation_and_telemetry(engine):
    from types import SimpleNamespace

    from vayca_agent.services.conversation_learning import MemorySuggestion

    class Model:
        calls = 0

        def with_structured_output(self, *args, **kwargs):
            return self

        async def ainvoke(self, messages):
            self.calls += 1
            return {
                "parsed": MemorySuggestion(
                    key="seat_preference", value="aisle", quote=messages[-1][1]
                ),
                "raw": SimpleNamespace(usage_metadata={"input_tokens": 101, "output_tokens": 20}),
            }

    factory = create_session_factory(engine)
    async with factory() as session:
        repo = Repository(session)
        tenant = await repo.create_tenant("learning", "Learning")
        user = await repo.create_user(tenant.id, display_name="Traveler")
        other = await repo.create_user(tenant.id, display_name="Other")
        other_tenant = await repo.create_tenant("learning-other", "Other tenant")
        outsider = await repo.create_user(other_tenant.id, display_name="Outsider")
        await session.commit()
    model = Model()
    coordinator = ApplicationCoordinator(factory, learning_model=model)
    runtime = Runtime(coordinator, graph=None)
    envelope = IncomingEnvelope(
        tenant_id=tenant.id,
        user_id=user.id,
        channel=Channel.WHATSAPP,
        provider="whatsapp",
        external_message_id="preference",
        external_thread_id="learning-thread",
        sender="15550001",
        text="I always pick the aisle so I can get up",
        timestamp=datetime.now(UTC),
    )
    await coordinator.persist_message(envelope, thread_id="learning-thread")
    reply = await runtime._trip_query_reply(envelope)
    assert "isn't saved" in reply
    choices = await coordinator._whatsapp_choices(envelope, reply)
    assert [c["title"] for c in choices] == ["Save", "Don't save"]
    ask = envelope.model_copy(update={"text": "What do you remember about me?"})
    assert "haven't saved" in await runtime._trip_query_reply(ask)
    assert model.calls == 1
    click = envelope.model_copy(
        update={"text": "", "metadata": {"interactive_reply_id": choices[0]["id"]}}
    )
    assert await coordinator.intake_reply(click.model_copy(update={"user_id": other.id})) is None
    assert "Saved" in await coordinator.intake_reply(click)
    assert "expired" in await coordinator.intake_reply(click)
    assert "aisle" in await coordinator.intake_reply(ask)
    async with factory() as session:
        saved = await Repository(session).get_preference(
            tenant.id, user_id=user.id, preference_key="seat_preference"
        )
        assert saved.value["learning_evidence"]["quote"] == envelope.text

    # Later explicit correction invalidates an earlier proposed memory button.
    reply = await coordinator.learn_from_message(envelope)
    old = (await coordinator._whatsapp_choices(envelope, reply))[0]["id"]
    await coordinator.intake_reply(envelope.model_copy(update={"text": "I prefer window seats"}))
    assert "expired" in await coordinator.intake_reply(
        click.model_copy(update={"metadata": {"interactive_reply_id": old}})
    )
    assert "window" in await coordinator.intake_reply(ask)
    reply = await coordinator.learn_from_message(envelope)
    reject = (await coordinator._whatsapp_choices(envelope, reply))[1]["id"]
    assert "won't save" in await coordinator.intake_reply(
        click.model_copy(update={"metadata": {"interactive_reply_id": reject}})
    )
    await coordinator.intake_reply(envelope.model_copy(update={"text": "not helpful"}))
    await coordinator.record_telemetry(
        envelope,
        "delivery",
        status="failed",
        http_status=401,
        raw_text="PRIVATE_SENTINEL",
        access_token="SECRET_SENTINEL",
    )
    report = await coordinator.get_telemetry(tenant.id, user.id)
    assert any(e["details"].get("http_status") == 401 for e in report["events"])
    assert any(e["event"] == "agent.feedback" for e in report["events"])
    assert any(e["details"].get("input_tokens") == 101 for e in report["events"])
    assert "SENTINEL" not in str(report) and envelope.text not in str(report)
    assert (await coordinator.get_telemetry(tenant.id, other.id))["events"] == []
    assert (await coordinator.get_telemetry(other_tenant.id, outsider.id))["events"] == []

    class Adapter:
        fail = False

        async def send(self, message):
            import httpx

            if self.fail:
                raise httpx.HTTPStatusError(
                    "SECRET_SENTINEL",
                    request=httpx.Request("POST", "https://example.com"),
                    response=httpx.Response(401),
                )
            return SimpleNamespace(accepted=True)

    adapter = Adapter()
    coordinator.channel_registry.register("whatsapp", adapter)
    outbound = envelope.model_copy(
        update={
            "external_message_id": "delivery-check",
            "metadata": {"channel_adapter": "whatsapp"},
        }
    )
    await coordinator.send_message_text(outbound, "test reply")
    await coordinator.send_message_text(outbound, "test reply")
    adapter.fail = True
    import httpx

    with pytest.raises(httpx.HTTPStatusError):
        await coordinator.send_message_text(
            outbound.model_copy(update={"external_message_id": "delivery-failure"}), "reply"
        )
    report = await coordinator.get_telemetry(tenant.id, user.id)
    statuses = [e["details"].get("status") for e in report["events"]]
    assert {"provider_accepted", "duplicate", "failed"} <= set(statuses)
    assert "SENTINEL" not in str(report)
    async with factory() as session:
        from vayca_agent.db.models import AuditLog

        rows = (
            (await session.execute(select(AuditLog).where(AuditLog.tenant_id == tenant.id)))
            .scalars()
            .all()
        )
        assert all("SENTINEL" not in str(row.details) for row in rows)


@pytest.mark.asyncio
async def test_trip_assignment_requires_confirmation_and_queries_remember_selection(engine):
    factory = create_session_factory(engine)
    async with factory() as session:
        repo = Repository(session)
        tenant = await repo.create_tenant("intake", "Intake")
        user = await repo.create_user(tenant.id, display_name="Traveler")
        other = await repo.create_user(tenant.id, display_name="Other traveler")
        trip = await repo.create_trip(
            tenant.id,
            owner_user_id=user.id,
            name="St Louis",
            destination="STL",
            starts_on=date(2026, 9, 24),
            ends_on=date(2026, 9, 28),
        )
        await session.commit()
    coordinator = ApplicationCoordinator(factory)
    envelope = IncomingEnvelope(
        tenant_id=tenant.id,
        user_id=user.id,
        channel=Channel.WHATSAPP,
        provider="whatsapp",
        external_message_id="sea-photo",
        external_thread_id="sender-1",
        sender="15555550123",
        timestamp=datetime.now(UTC),
        text="",
    )
    row, _ = await coordinator.persist_message(envelope, thread_id="sender-1")
    result = await coordinator.record_attachment_extraction(
        envelope,
        row.id,
        0,
        MessageAttachment(filename="flight.jpg", content_type="image/jpeg"),
        ReservationExtraction(
            kind=TripItemKind.FLIGHT,
            external_id="DL2635",
            departure_airport="SEA",
            arrival_airport="SFO",
            departure_date=date(2026, 9, 10),
            starts_at=datetime(2026, 9, 11, 0, 51, tzinfo=UTC),
            ends_at=datetime(2026, 9, 11, 3, 7, tzinfo=UTC),
        ),
    )
    assert result["needs_confirmation"] is True
    assert "separate trip" in await coordinator.pending_trip_question(envelope)
    listing = await coordinator.get_query_trip(
        envelope.model_copy(update={"text": "What are my trips"})
    )
    assert "St Louis" in listing
    assert "SEA → SFO" in listing
    assert "still needs your decision" in listing
    async with factory() as session:
        repo = Repository(session)
        assert len(await repo.list_trips(tenant.id, owner_user_id=user.id)) == 1
        assert (await repo.get_trip(tenant.id, trip.id)).starts_on == date(2026, 9, 24)
    coordinator = ApplicationCoordinator(factory)  # pending decision survives restart
    assert (
        await coordinator.pending_trip_question(envelope.model_copy(update={"user_id": other.id}))
        is None
    )
    question = await coordinator.pending_trip_question(envelope)
    choices = await coordinator._whatsapp_choices(envelope, question)
    assert choices[0] == {"id": f"vayca:new:{row.id}", "title": "New trip"}
    assert choices[1]["id"] == f"vayca:join:{row.id}:{trip.id}"
    stale = envelope.model_copy(
        update={"metadata": {"interactive_reply_id": f"vayca:new:{uuid4()}"}}
    )
    assert "older photo" in await coordinator.intake_reply(stale)
    answer = await coordinator.intake_reply(
        envelope.model_copy(update={"metadata": {"interactive_reply_id": choices[0]["id"]}})
    )
    assert "separate trip" in answer
    assert "home airport" in answer
    listing = await coordinator.get_query_trip(
        envelope.model_copy(update={"text": "What are my trips"})
    )
    assert "SEA → SFO" in listing and "St Louis" in listing
    assert "still needs your decision" not in listing
    trip_choices = await coordinator._whatsapp_choices(envelope, listing)
    assert len(trip_choices) == 2
    assert all(item["id"].startswith("vayca:trip:") for item in trip_choices)
    selected = envelope.model_copy(
        update={"text": "show my trip", "metadata": {"interactive_reply_id": trip_choices[0]["id"]}}
    )
    assert await coordinator.intake_reply(selected) is None
    assert (await coordinator.get_query_trip(selected))["trip"]["starts_on"] == "2026-09-10"
    forbidden = selected.model_copy(
        update={"metadata": {"interactive_reply_id": f"vayca:trip:{uuid4()}"}}
    )
    assert "isn't available" in await coordinator.intake_reply(forbidden)
    answer = await coordinator.intake_reply(envelope.model_copy(update={"text": "home SFO"}))
    assert "Saved SFO" in answer
    async with factory() as session:
        repo = Repository(session)
        assert (await repo.get_user(tenant.id, user.id)).home_airport == "SFO"
        assert (await repo.get_user(tenant.id, other.id)).home_airport is None
    choice = await coordinator.get_query_trip(
        envelope.model_copy(update={"text": "status of my first trip"})
    )
    assert choice["trip"]["starts_on"] == "2026-09-10"
    followup = await coordinator.get_query_trip(
        envelope.model_copy(update={"text": "weather when I go"})
    )
    assert followup["trip"]["id"] == choice["trip"]["id"]
    await coordinator.get_query_trip(envelope.model_copy(update={"text": "trip 2"}))
    seattle = await coordinator.get_query_trip(
        envelope.model_copy(update={"text": "What time is my Seattle flight?"})
    )
    assert seattle["trip"]["id"] == choice["trip"]["id"]
    followup = await coordinator.get_query_trip(
        envelope.model_copy(update={"text": "weather when I go"})
    )
    assert followup["trip"]["id"] == seattle["trip"]["id"]
    with pytest.raises(TenantScopeError):
        await coordinator.get_query_trip(
            envelope.model_copy(update={"user_id": other.id, "text": "my Seattle flight"})
        )
    greeting = await coordinator.intake_reply(envelope.model_copy(update={"text": "Hi Vayca"}))
    assert "Hi, I'm Vayca" in greeting
    assert "What's your home airport" not in greeting
    adapter = ConsoleChannelAdapter()
    coordinator.channel_registry = ChannelRegistry({"whatsapp": adapter})
    coordinator.onboarding_flow_id = "123456"
    await coordinator.send_message_text(envelope, greeting)
    token = adapter.last_message.metadata["whatsapp_flow"]["token"]
    response = {
        "form": "vayca_onboarding_v1",
        "flow_token": token,
        "home_airport": "SEA",
        "reminders": "yes",
    }
    submitted = envelope.model_copy(update={"text": "", "metadata": {"flow_response": response}})
    assert (
        await coordinator.intake_reply(submitted.model_copy(update={"user_id": other.id})) is None
    )
    invalid = submitted.model_copy(
        update={"metadata": {"flow_response": {**response, "flow_token": "wrong"}}}
    )
    assert "isn't yours" in await coordinator.intake_reply(invalid)
    assert "automated delivery isn't enabled" in await coordinator.intake_reply(submitted)
    assert "isn't yours" in await coordinator.intake_reply(submitted)  # token is single-use
    async with factory() as session:
        conversation = (await session.execute(select(Conversation))).scalar_one()
        assert conversation.metadata_json["reminders_opt_in"] is True
        assert conversation.metadata_json["reminder_delivery_enabled"] is False
        assert (await Repository(session).get_user(tenant.id, user.id)).home_airport == "SEA"
        assert (await Repository(session).get_user(tenant.id, other.id)).home_airport is None
    assert "reminders are off" in await coordinator.intake_reply(
        envelope.model_copy(update={"text": "STOP"})
    )
    async with factory() as session:
        conversation = (await session.execute(select(Conversation))).scalar_one()
        assert conversation.metadata_json["reminders_opt_in"] is False


@pytest.mark.asyncio
async def test_personal_memory_and_booking_evidence_are_scoped(engine):
    factory = create_session_factory(engine)
    coordinator = ApplicationCoordinator(factory)
    runtime = Runtime(coordinator, None)
    envelopes, trips = [], []
    async with factory() as session:
        repo = Repository(session)
        tenant = await repo.create_tenant("memory-a", "Memory A")
        tenant_b = await repo.create_tenant("memory-b", "Memory B")
        for index, tenant_id in enumerate((tenant.id, tenant.id, tenant_b.id)):
            user = await repo.create_user(tenant_id, display_name=f"Traveler {index}")
            trips.append(
                await repo.create_trip(
                    tenant_id,
                    owner_user_id=user.id,
                    name="Seattle",
                    starts_on=date(2026, 9, 10),
                    ends_on=date(2026, 9, 10),
                )
            )
            envelopes.append(
                IncomingEnvelope(
                    tenant_id=tenant_id,
                    user_id=user.id,
                    channel=Channel.WHATSAPP,
                    provider="whatsapp",
                    sender=f"1555555012{index}",
                    external_thread_id=f"memory-{index}",
                    external_message_id=f"photo-{index}",
                    timestamp=datetime.now(UTC),
                    text="",
                    metadata={
                        "reservation_extractions": [
                            {
                                "external_id": "DL2635",
                                "evidence": [
                                    {
                                        "source": f"photo-{index}",
                                        "excerpt": (
                                            f"Checked baggage: {index + 1} bag included. "
                                            f"Receipt MARKER{index}."
                                        ),
                                    }
                                ],
                            }
                        ]
                    },
                )
            )
        await session.commit()
    for index, envelope in enumerate(envelopes):
        message, _ = await coordinator.persist_message(
            envelope, thread_id=envelope.external_thread_id
        )
        async with factory() as session:
            await Repository(session).create_trip_item(
                envelope.tenant_id,
                trip_id=trips[index].id,
                kind=TripItemKind.FLIGHT,
                title="DL2635",
                external_id="DL2635",
                metadata={
                    "departure_airport": "SEA",
                    "arrival_airport": "SFO",
                    "source_message_id": str(message.id),
                },
            )
            await session.commit()
    own, other, cross_tenant = envelopes

    async def ask(envelope, question):
        return await runtime._trip_query_reply(envelope.model_copy(update={"text": question}))

    assert "Saved aisle" in await ask(own, "I prefer aisle seats")
    assert "Saved window" in await ask(own, "Change my seat preference to window")
    assert "Saved I avoid tight connections" in await ask(
        own, "Remember that I avoid tight connections"
    )
    assert "Saved SFO" in await ask(own, "Change my home airport to SFO")
    assert "timezone" in await ask(own, "Set my quiet hours to 99:00-07:00 Mars/Olympus")
    assert "not enabled" in await ask(own, "Set my quiet hours to 22:00-07:00 America/Los_Angeles")
    runtime = Runtime(ApplicationCoordinator(factory), None)  # memory survives restart
    remembered = await ask(own, "What do you remember about me?")
    assert "window" in remembered and "aisle" not in remembered and "SFO" in remembered
    assert "window" in await ask(own, "What is my seat preference?")
    assert "tight connections" in remembered
    for envelope in (other, cross_tenant):
        assert "window" not in await ask(envelope, "What do you remember about me?")
    async with factory() as session:
        preference = await Repository(session).get_preference(
            own.tenant_id, user_id=own.user_id, preference_key="seat_preference"
        )
        assert preference.value["confirmed"] is True
        assert preference.value["source_message_id"] == str(own.envelope_id)
        assert preference.value["source_external_message_id"] == own.external_message_id
    assert "Removed" in await ask(own, "Forget my seat preference")
    assert "window" not in await ask(own, "Show my preferences")
    assert "haven't told me" in await ask(own, "What is my seat preference?")
    assert "Removed" in await ask(own, "Forget that I avoid tight connections")
    assert "tight connections" not in await ask(own, "Show my memory")
    assert "Removed" in await ask(own, "Forget my home airport")
    assert "SFO" not in await ask(own, "Show my memory")
    answer = await ask(own, "Does my Seattle ticket include a checked bag?")
    assert "MARKER0" in answer and "MARKER1" not in answer and "MARKER2" not in answer
    assert "Photo " in answer and "not a live" in answer
    assert "couldn't find evidence" in await ask(own, "Is my Seattle ticket refundable?")
    for envelope in (other, cross_tenant):
        assert "couldn't find evidence" in await coordinator.booking_evidence_reply(
            envelope, trips[0].id, "baggage"
        )


@pytest.mark.asyncio
async def test_event_execution_idempotency_and_tenant_isolation(engine: AsyncEngine) -> None:
    factory = create_session_factory(engine)
    async with factory() as session:
        repo = Repository(session)
        tenant_a = await repo.create_tenant("tenant-a", "Tenant A")
        tenant_b = await repo.create_tenant("tenant-b", "Tenant B")
        user_a = await repo.create_user(tenant_a.id, display_name="A")
        trip_a = await repo.create_trip(
            tenant_a.id,
            owner_user_id=user_a.id,
            name="Chicago",
            destination="Chicago, IL",
            starts_on=date(2026, 9, 10),
            ends_on=date(2026, 9, 12),
        )
        flight = await repo.create_trip_item(
            tenant_a.id,
            trip_id=trip_a.id,
            kind=TripItemKind.FLIGHT,
            title="UA218",
        )
        traveler, traveler_inserted = await repo.get_or_create_trip_traveler(
            tenant_a.id,
            trip_id=trip_a.id,
            display_name="Neha Example",
        )
        same_traveler, duplicate_traveler_inserted = await repo.get_or_create_trip_traveler(
            tenant_a.id,
            trip_id=trip_a.id,
            display_name="  neha   example ",
        )
        assignment, assignment_inserted = await repo.link_trip_item_traveler(
            tenant_a.id,
            trip_id=trip_a.id,
            trip_item_id=flight.id,
            traveler_id=traveler.id,
        )
        duplicate_assignment, duplicate_assignment_inserted = await repo.link_trip_item_traveler(
            tenant_a.id,
            trip_id=trip_a.id,
            trip_item_id=flight.id,
            traveler_id=traveler.id,
        )
        assert traveler_inserted is True
        assert duplicate_traveler_inserted is False
        assert same_traveler.id == traveler.id
        assert assignment_inserted is True
        assert duplicate_assignment_inserted is False
        assert duplicate_assignment.id == assignment.id
        action = await repo.create_proposed_action(
            tenant_a.id,
            trip_id=trip_a.id,
            action_type=ActionType.RESEARCH_OPTIONS,
            title="Find dinner",
            description="Find a replacement dinner",
            idempotency_key="action:chicago:dinner",
            estimated_cost=Decimal("42.50"),
            currency="USD",
            reversible=False,
            status="proposed",
        )
        assert trip_a.destination == "Chicago, IL"
        assert action.estimated_cost == Decimal("42.50")
        assert action.currency == "USD"
        assert action.reversible is False
        assert action.status == "proposed"
        event_a, inserted = await repo.record_external_event(
            tenant_a.id,
            event_type="flight.updated",
            source_provider="fake-flight",
            external_event_id="UA218-1",
            payload={"arrival": "21:05"},
        )
        duplicate_a, inserted_duplicate = await repo.record_external_event(
            tenant_a.id,
            event_type="flight.updated",
            source_provider="fake-flight",
            external_event_id="UA218-1",
            payload={"arrival": "ignored"},
        )
        assert inserted is True
        assert inserted_duplicate is False
        assert duplicate_a.id == event_a.id
        assert duplicate_a.payload == {"arrival": "21:05"}
        event_a.graph_thread_id = "thread:ua218"
        marked = await repo.mark_external_event(
            tenant_a.id,
            event_a.id,
            status=EventProcessingStatus.PROCESSED,
        )
        assert marked.graph_thread_id == "thread:ua218"

        execution, execution_inserted = await repo.get_or_create_execution(
            tenant_a.id,
            proposed_action_id=action.id,
            idempotency_key="execute:action:chicago:dinner",
        )
        retry, retry_inserted = await repo.get_or_create_execution(
            tenant_a.id,
            proposed_action_id=action.id,
            idempotency_key="execute:action:chicago:dinner",
        )
        assert execution_inserted is True
        assert retry_inserted is False
        assert retry.id == execution.id
        started_at = datetime(2026, 9, 2, 12, tzinfo=UTC)
        completed_at = datetime(2026, 9, 2, 12, 1, tzinfo=UTC)
        await repo.update_execution(
            tenant_a.id,
            execution.id,
            status=ExecutionStatus.RUNNING,
            started_at=started_at,
        )
        completed = await repo.update_execution(
            tenant_a.id,
            execution.id,
            status=ExecutionStatus.SUCCEEDED,
            completed_at=completed_at,
            result={"simulated": True},
        )
        assert completed.started_at == started_at
        assert completed.completed_at == completed_at

        assert (
            await repo.get_external_event(
                tenant_b.id,
                source_provider="fake-flight",
                external_event_id="UA218-1",
            )
            is None
        )
        assert await repo.get_trip(tenant_b.id, trip_a.id) is None
        await session.commit()


@pytest.mark.asyncio
async def test_approval_can_only_be_resolved_once(engine: AsyncEngine) -> None:
    factory = create_session_factory(engine)
    async with factory() as session:
        repo = Repository(session)
        tenant = await repo.create_tenant(f"tenant-{uuid4()}", "Tenant")
        tenant_b = await repo.create_tenant(f"tenant-{uuid4()}", "Other Tenant")
        user = await repo.create_user(tenant.id, display_name="A")
        trip = await repo.create_trip(
            tenant.id,
            owner_user_id=user.id,
            name="Chicago",
            starts_on=date(2026, 9, 10),
            ends_on=date(2026, 9, 12),
        )
        action = await repo.create_proposed_action(
            tenant.id,
            trip_id=trip.id,
            action_type=ActionType.RESEARCH_OPTIONS,
            title="Find dinner",
            description="Find a replacement dinner",
            idempotency_key="action:approval:1",
        )
        approval = await repo.create_approval(
            tenant.id,
            trip_id=trip.id,
            proposed_action_id=action.id,
            requested_by_user_id=user.id,
            graph_thread_id="chicago-thread",
        )
        ensured = await repo.ensure_approval(
            tenant.id,
            trip_id=trip.id,
            proposed_action_id=action.id,
            graph_thread_id="chicago-thread-retry",
            requested_by_user_id=user.id,
            approval_id=approval.id,
        )
        assert ensured.id == approval.id
        assert ensured.graph_thread_id == "chicago-thread-retry"
        assert (await repo.get_approval_by_id(tenant.id, approval.id)) is ensured
        assert await repo.get_approval_by_id(tenant_b.id, approval.id) is None
        resolved = await repo.resolve_approval(
            tenant.id,
            approval.id,
            status=ApprovalStatus.APPROVED,
            response="yes",
            responded_by_user_id=user.id,
        )
        assert resolved.status is ApprovalStatus.APPROVED
        with pytest.raises(ApprovalAlreadyResolvedError):
            await repo.resolve_approval(
                tenant.id,
                approval.id,
                status=ApprovalStatus.REJECTED,
                response="no",
                responded_by_user_id=user.id,
            )


@pytest.mark.asyncio
async def test_whatsapp_photos_collate_into_one_trip_with_local_dates(
    engine: AsyncEngine,
) -> None:
    factory = create_session_factory(engine)
    async with factory() as session:
        repo = Repository(session)
        tenant = await repo.create_tenant("whatsapp-test", "WhatsApp Test")
        user = await repo.create_user(tenant.id, display_name="Traveler")
        await session.commit()

    class FakeAttachmentService:
        async def capture(self, attachment, *, storage_key):
            return attachment.model_copy(update={"url": None, "storage_key": storage_key})

        async def aclose(self):
            return None

    class FakeReservationExtractor:
        calls = 0

        async def extract_document(self, attachment, *, reference_datetime):
            del attachment, reference_datetime
            self.calls += 1
            if self.calls == 1:
                return ReservationDocumentExtraction(
                    journey_origin_airport="SFO",
                    journey_destination_airport="STL",
                    journey_starts_on=date(2026, 9, 24),
                    reservations=[
                        ReservationExtraction(
                            kind=TripItemKind.FLIGHT,
                            title="DL681",
                            external_id="DL681",
                            departure_airport="SFO",
                            arrival_airport="ATL",
                            departure_date=date(2026, 9, 24),
                            starts_at=datetime(2026, 9, 25, 6, 30, tzinfo=UTC),
                        )
                    ],
                )
            return ReservationDocumentExtraction(
                journey_origin_airport="SFO",
                journey_destination_airport="STL",
                journey_starts_on=date(2026, 9, 28),
                journey_ends_on=date(2026, 9, 29),
                reservations=[
                    ReservationExtraction(
                        kind=TripItemKind.FLIGHT,
                        title="DL1492",
                        external_id="DL1492",
                        departure_airport="STL",
                        arrival_airport="SLC",
                        departure_date=date(2026, 9, 28),
                        starts_at=datetime(2026, 9, 29, 1, 55, tzinfo=UTC),
                    )
                ],
            )

    def unit_of_work() -> UnitOfWork:
        return UnitOfWork(factory)

    channels = ChannelRegistry({"console": ConsoleChannelAdapter()})
    coordinator = ApplicationCoordinator(
        factory,
        channel_registry=channels,
        unit_of_work_factory=unit_of_work,
    )
    runtime = Runtime(
        coordinator,
        graph=None,
        attachment_service=FakeAttachmentService(),
        reservation_extractor=FakeReservationExtractor(),
    )

    results = []
    for index in (1, 2):
        envelope = IncomingEnvelope(
            tenant_id=tenant.id,
            user_id=user.id,
            channel=Channel.WHATSAPP,
            provider="loopmessage",
            external_message_id=f"message-{index}",
            external_thread_id="+15555550123",
            sender="+15555550123",
            text="",
            attachments=[
                MessageAttachment(
                    filename=f"itinerary-{index}.jpg",
                    content_type="image/jpeg",
                    url=f"https://media.test/itinerary-{index}.jpg",
                )
            ],
            timestamp=datetime(2026, 9, 3, 12, index, tzinfo=UTC),
            metadata={"channel_adapter": "loopmessage"},
        )
        results.append(
            await runtime.process_webhook(
                provider="loopmessage",
                webhook_id=f"delivery-{index}",
                payload={"event": "message_inbound"},
                envelope=envelope,
                thread_id=envelope.external_thread_id,
            )
        )

    assert results[1]["attachments"][0]["needs_confirmation"] is True
    assert "separate trip" in await coordinator.pending_trip_question(envelope)
    reply = await coordinator.intake_reply(envelope.model_copy(update={"text": "trip 1"}))
    assert "selected trip" in reply
    await runtime.aclose()

    async with factory() as session:
        repo = Repository(session)
        trips = await repo.list_trips(tenant.id, owner_user_id=user.id)
        items = await repo.list_trip_items(tenant.id, trips[0].id)
        conversations = list(
            (
                await session.execute(
                    select(Conversation).where(
                        Conversation.tenant_id == tenant.id,
                        Conversation.owner_user_id == user.id,
                    )
                )
            ).scalars()
        )

    assert results[0]["attachments"][0]["trip_id"] == str(trips[0].id)
    assert len(trips) == 1
    assert (trips[0].starts_on, trips[0].ends_on) == (
        date(2026, 9, 24),
        date(2026, 9, 29),
    )
    assert [item.external_id for item in items] == ["DL681", "DL1492"]
    assert len(conversations) == 1
