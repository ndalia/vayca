import asyncio
import os
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncEngine

from vayca_agent.channels.console import ConsoleChannelAdapter
from vayca_agent.channels.registry import ChannelRegistry
from vayca_agent.db.models import (
    AuditLog,
    Base,
    Conversation,
    InboundWork,
    Message,
    MonitoringObservation,
    MonitoringSubscription,
    OutboundDelivery,
    Preference,
)
from vayca_agent.db.repositories import ApprovalAlreadyResolvedError, Repository, TenantScopeError
from vayca_agent.db.session import UnitOfWork, active_inbox, create_engine, create_session_factory
from vayca_agent.domain.enums import (
    ActionType,
    ApprovalStatus,
    Channel,
    EventProcessingStatus,
    ExecutionStatus,
    TripItemKind,
)
from vayca_agent.domain.messages import IncomingEnvelope, MessageAttachment
from vayca_agent.domain.providers import FlightObservation
from vayca_agent.services.conversation_state import decide_turn
from vayca_agent.services.coordinator import ApplicationCoordinator
from vayca_agent.services.flight_alerts import FlightAlertNotifier, live_flight_states
from vayca_agent.services.reservation_extractor import (
    ReservationDocumentExtraction,
    ReservationExtraction,
)
from vayca_agent.services.runtime import Runtime
from vayca_agent.workers.monitor import MonitorChange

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
        await connection.execute(text("CREATE EXTENSION IF NOT EXISTS postgis"))
        await connection.run_sync(Base.metadata.create_all)
    yield value
    async with value.begin() as connection:
        await connection.run_sync(Base.metadata.drop_all)
    await value.dispose()


@pytest.mark.asyncio
async def test_worker_readiness_is_tenant_scoped_fresh_and_schema_bound(engine):
    from datetime import timedelta

    from sqlalchemy import delete, func, text, update

    from vayca_agent.db.models import MonitoringSubscription, WorkerHeartbeat
    from vayca_agent.services.readiness import _database_probe, record_poll

    factory = create_session_factory(engine)
    async with factory() as session:
        repo = Repository(session)
        first = await repo.create_tenant("ready-first", "First")
        second = await repo.create_tenant("ready-second", "Second")
        await session.commit()

    assert await _database_probe(factory, None)  # No configured channel or active work.
    assert not await _database_probe(factory, first.id)

    for role in ("inbox", "delivery"):
        await record_poll(factory, first.id, role)
    assert await _database_probe(factory, first.id)
    assert not await _database_probe(factory, second.id)
    await record_poll(factory, first.id, "inbox")  # Idempotent same-role poll.

    for offset in (timedelta(minutes=-3), timedelta(minutes=3)):
        async with factory() as session, session.begin():
            await session.execute(
                update(WorkerHeartbeat)
                .where(
                    WorkerHeartbeat.tenant_id == first.id,
                    WorkerHeartbeat.role == "inbox",
                )
                .values(completed_at=func.clock_timestamp() + offset)
            )
        assert not await _database_probe(factory, first.id)
    await record_poll(factory, first.id, "inbox")

    async with factory() as session, session.begin():
        session.add(
            MonitoringSubscription(
                tenant_id=second.id, provider="fake", subject="test", status="active"
            )
        )
    await record_poll(factory, first.id, "monitor")
    assert not await _database_probe(factory, first.id)
    from vayca_agent.providers.registry import ProviderRegistry
    from vayca_agent.workers.monitor import MonitorWorker

    async with factory() as session, session.begin():
        await session.execute(
            update(MonitoringSubscription).values(
                next_check_at=func.clock_timestamp() + timedelta(hours=1)
            )
        )
    assert await MonitorWorker(factory, ProviderRegistry()).poll_once(second.id) == []
    assert await _database_probe(factory, first.id)
    async with factory() as session, session.begin():
        await session.execute(delete(WorkerHeartbeat).where(WorkerHeartbeat.tenant_id == second.id))
    assert not await _database_probe(factory, first.id)

    # Apply only the new migration against disposable tables and verify both directions.
    import importlib.util
    from pathlib import Path

    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    path = Path(__file__).parents[2] / "migrations/versions/0009_worker_heartbeats.py"
    spec = importlib.util.spec_from_file_location("heartbeat_migration", path)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)

    def migrate(connection):
        with Operations.context(MigrationContext.configure(connection)):
            migration.downgrade()
            migration.upgrade()

    async with engine.begin() as connection:
        await connection.run_sync(migrate)
    assert not await _database_probe(factory, first.id)
    async with engine.begin() as connection:
        await connection.execute(text("ALTER TABLE worker_heartbeats RENAME TO hidden_heartbeats"))
    try:
        with pytest.raises(Exception):
            await _database_probe(factory, first.id)
    finally:
        async with engine.begin() as connection:
            await connection.execute(
                text("ALTER TABLE hidden_heartbeats RENAME TO worker_heartbeats")
            )


@pytest.mark.asyncio
async def test_live_flight_states_ignore_subscriptions_for_non_flight_items(engine):
    factory = create_session_factory(engine)
    observed_at = datetime.now(UTC)
    async with factory() as session:
        repo = Repository(session)
        tenant = await repo.create_tenant("live-state-scope", "Live state scope")
        user = await repo.create_user(tenant.id, display_name="Traveler")
        trip = await repo.create_trip(
            tenant.id,
            owner_user_id=user.id,
            name="Scoped trip",
            starts_on=date(2026, 9, 2),
            ends_on=date(2026, 9, 3),
        )
        hotel = await repo.create_trip_item(
            tenant.id,
            trip_id=trip.id,
            kind=TripItemKind.HOTEL,
            title="Hotel",
        )
        subscription = await repo.create_monitoring_subscription(
            tenant.id,
            provider="synthetic-flight",
            subject="UA218#2026-09-02",
            trip_id=trip.id,
            user_id=user.id,
            metadata={"trip_item_id": str(hotel.id)},
        )
        subscription.last_state_payload = FlightObservation(
            flight_number="UA218",
            observed_at=observed_at,
            status="delayed",
            delay_minutes=45,
            source="synthetic-flight",
        ).model_dump(mode="json")
        subscription.last_state_observed_at = observed_at
        await session.commit()

        states = await live_flight_states(repo, tenant.id, trip.id, now=observed_at)

    assert states == []


@pytest.mark.asyncio
async def test_monitoring_claim_migration_is_idempotent(engine: AsyncEngine) -> None:
    import importlib.util
    from pathlib import Path

    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    from sqlalchemy import inspect

    path = Path(__file__).parents[2] / "migrations/versions/0030_monitoring_claim.py"
    spec = importlib.util.spec_from_file_location("monitoring_claim_migration", path)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)

    def migrate(connection, direction):
        with Operations.context(MigrationContext.configure(connection)):
            getattr(migration, direction)()

    async with engine.begin() as connection:
        await connection.run_sync(migrate, "downgrade")
        await connection.run_sync(migrate, "upgrade")
        await connection.run_sync(migrate, "upgrade")

        def schema(sync_connection):
            inspector = inspect(sync_connection)
            columns = {item["name"] for item in inspector.get_columns("monitoring_subscriptions")}
            constraints = {
                item["name"] for item in inspector.get_unique_constraints("monitoring_observations")
            }
            return columns, constraints

        columns, constraints = await connection.run_sync(schema)
    assert {"monitor_claim_token", "monitor_lease_expires_at"} <= columns
    assert "uq_monitoring_observations_fingerprint" not in constraints


@pytest.mark.asyncio
async def test_named_itinerary_overrides_active_trip(engine):
    from types import SimpleNamespace as NS

    from vayca_agent.domain.messages import SendResult
    from vayca_agent.services.plan_conversation import plan_reply
    from vayca_agent.services.plans import grant_scope
    from vayca_agent.services.recommendations import Option, Options

    factory = create_session_factory(engine)
    async with factory() as session:
        repo = Repository(session)
        tenant = await repo.create_tenant("route-test", "Route test")
        user = await repo.create_user(tenant.id, display_name="Owner")
        trips = []
        for origin, destination in (("SEA", "SFO"), ("SFO", "STL")):
            trip = await repo.create_trip(
                tenant.id,
                owner_user_id=user.id,
                name=f"{origin} to {destination}",
                starts_on=date(2026, 9, 10),
                ends_on=date(2026, 9, 12),
            )
            await repo.create_trip_item(
                tenant.id,
                trip_id=trip.id,
                kind=TripItemKind.FLIGHT,
                title="Flight",
                metadata={"departure_airport": origin, "arrival_airport": destination},
            )
            trips.append(trip)
        await session.commit()
    envelope = IncomingEnvelope(
        tenant_id=tenant.id,
        user_id=user.id,
        channel=Channel.WHATSAPP,
        provider="whatsapp",
        sender="15550009999",
        external_message_id="route-message",
        external_thread_id="route-thread",
        text="open my Seattle itinerary",
        timestamp=datetime(2026, 9, 9, tzinfo=UTC),
    )
    coordinator = ApplicationCoordinator(factory, itinerary_base_url="https://example.com")
    await coordinator.persist_message(envelope, thread_id="route-thread")
    runtime = Runtime(coordinator, graph=None)
    pick = await runtime._trip_query_reply(envelope.model_copy(update={"text": "What's my plan?"}))
    assert "Which trip" in pick
    choice = envelope.model_copy(
        update={
            "text": "show my trip",
            "metadata": {"interactive_reply_id": f"vayca:trip:{trips[0].id}"},
        }
    )
    assert f"trip={trips[0].id}#" in await runtime._trip_query_reply(choice)
    for query, expected in (
        ("open my Seattle itinerary", trips[0]),
        ("Open my stl itinerary", trips[1]),
        ("open my Seattle to sfo itinerary", trips[0]),
        ("Fast, what's my plan?", trips[0]),
        ("Can I see my STL plan?", trips[1]),
    ):
        reply = await runtime._trip_query_reply(envelope.model_copy(update={"text": query}))
        assert expected.name in reply
        assert f"/itinerary?trip={expected.id}#" in reply
        token = reply.split("#", 1)[1].splitlines()[0]
        async with coordinator._unit_of_work() as uow:
            scope = await grant_scope(uow.repository, token)
            assert scope[2] == expected.id
    sent = []

    async def send(message):
        sent.append(message)
        return SendResult(channel=Channel.WHATSAPP, accepted=True)

    coordinator.channel_registry = ChannelRegistry({"whatsapp": NS(send=send)})
    delivery = envelope.model_copy(update={"metadata": {"channel_adapter": "whatsapp"}})
    assert await coordinator._send_message_text(delivery, reply) == "provider_accepted"
    assert "https://" not in sent[0].text
    assert f"trip={trips[1].id}#" in sent[0].metadata["whatsapp_cta"]["url"]
    mismatch = await coordinator.get_query_trip(
        envelope.model_copy(update={"text": "open Seattle to St. Louis itinerary"})
    )
    assert isinstance(mismatch, str) and "Which trip?" in mismatch
    # Initial interests are resumed for the original trip, without contaminating another trip.
    query = envelope.model_copy(update={"text": "Recommend a museum in Seattle"})
    assert "what sounds fun" in await runtime._trip_query_reply(query)
    calls = []

    async def fake_search(**kwargs):
        import json

        context = json.loads(kwargs["input"][1]["content"])
        calls.append(context)
        if "within 20 minutes" not in context["query"]:
            assert context["trip_interests"] == (
                "Art" if len(calls) == 3 else "Museums and food, under $40, no hiking"
            )
        option = Option(
            title="Museum",
            kind="dining" if "eat" in context["query"].casefold() else "activity",
            location="Seattle",
            reason="An indoor option",
            source_url="https://example.com/museum",
            source_title="Museum",
        )
        return NS(
            output_parsed=Options(options=[option]),
            usage=None,
            output=[NS(type="web_search_call", action=NS(sources=[{"url": option.source_url}]))],
        )

    coordinator.recommendation_client = NS(responses=NS(parse=fake_search))
    answer = envelope.model_copy(update={"text": "Museums and food, under $40, no hiking"})
    assert await plan_reply(coordinator, answer.model_copy(update={"user_id": uuid4()})) is None
    recommendations_reply = await runtime._trip_query_reply(answer)
    assert "1. Museum" in recommendations_reply
    assert (
        await coordinator._send_message_text(
            delivery.model_copy(
                update={"envelope_id": uuid4(), "external_message_id": "research-reply"}
            ),
            recommendations_reply,
        )
        == "provider_accepted"
    )
    assert "https://" not in sent[-1].text and "Nothing is booked" in sent[-1].text
    assert f"trip={trips[0].id}#" in sent[-1].metadata["whatsapp_cta"]["url"]
    assert len(calls) == 1
    assert "1. Museum" in await runtime._trip_query_reply(query)
    assert len(calls) == 2  # Uses the saved trip answer; does not ask again.
    assert "what sounds fun" in await runtime._trip_query_reply(
        envelope.model_copy(update={"text": "Recommend a museum for my STL trip"})
    )
    async with coordinator._unit_of_work() as uow:
        conversation = await uow.repository.find_conversation_by_thread(
            tenant.id,
            owner_user_id=user.id,
            provider="whatsapp",
            channel=Channel.WHATSAPP,
            external_thread_id="route-thread",
        )
        assert set(conversation.metadata_json["trip_interests"]) == {str(trips[0].id)}
        conversation.metadata_json = {**conversation.metadata_json, "awaiting_home_base": True}
    assert "1. Museum" in await runtime._trip_query_reply(
        envelope.model_copy(update={"text": "Art"})
    )
    async with coordinator._unit_of_work() as uow:
        saved_user = await uow.repository.get_user(tenant.id, user.id)
        assert saved_user.home_airport is None  # The interest is not mistaken for airport ART.
    assert "1. Museum" in await runtime._trip_query_reply(
        envelope.model_copy(update={"text": "Where should we eat in Seattle?"})
    )
    assert calls[-1]["query"] == "Where should we eat in Seattle?"
    unverified_route = await runtime._trip_query_reply(
        envelope.model_copy(update={"text": "Recommend a museum within 20 minutes in Seattle"})
    )
    assert "couldn't verify travel times" in unverified_route
    assert "starting point" in unverified_route
    assert "No plans were changed" in unverified_route
    assert "1. Museum" not in unverified_route
    assert "which idea to add" not in unverified_route


@pytest.mark.asyncio
async def test_itinerary_editor_and_text_plans_are_owned_and_versioned(engine):
    from types import SimpleNamespace as NS

    import httpx

    from vayca_agent.config import Settings
    from vayca_agent.main import create_app
    from vayca_agent.services.plan_conversation import DraftPlan, Proposal, plan_reply
    from vayca_agent.services.plans import PlanInput, agenda, issue_grant

    factory = create_session_factory(engine)
    async with factory() as session:
        repo = Repository(session)
        tenant = await repo.create_tenant("plan-test", "Plan test")
        user = await repo.create_user(tenant.id, display_name="Owner")
        other = await repo.create_user(tenant.id, display_name="Other")
        trip = await repo.create_trip(
            tenant.id,
            owner_user_id=user.id,
            name="Seattle weekend",
            destination="Seattle",
            starts_on=date(2026, 9, 10),
            ends_on=date(2026, 9, 12),
            timezone="America/Los_Angeles",
        )
        other_trip = await repo.create_trip(
            tenant.id,
            owner_user_id=other.id,
            name="Other trip",
            starts_on=date(2026, 9, 10),
            ends_on=date(2026, 9, 12),
        )
        flight = await repo.create_trip_item(
            tenant.id, trip_id=trip.id, kind=TripItemKind.FLIGHT, title="Imported flight"
        )
        monitor = await repo.create_monitoring_subscription(
            tenant.id,
            provider="synthetic-flight",
            subject="UA218#2026-09-10",
            trip_id=trip.id,
            user_id=user.id,
            metadata={"trip_item_id": str(flight.id)},
        )
        monitor.last_state_payload = FlightObservation(
            flight_number="UA218",
            observed_at=datetime.now(UTC),
            status="delayed",
            delay_minutes=45,
            departure_terminal="2",
            departure_gate="B12",
            source="synthetic-flight",
        ).model_dump(mode="json")
        monitor.last_state_observed_at = datetime.now(UTC)
        await session.commit()
    envelope = IncomingEnvelope(
        tenant_id=tenant.id,
        user_id=user.id,
        channel=Channel.WHATSAPP,
        provider="whatsapp",
        sender="15550009999",
        external_message_id="plan-message",
        external_thread_id="plan-thread",
        text="Dinner Friday at Spinasse at 7 pm",
        timestamp=datetime(2026, 9, 9, tzinfo=UTC),
    )
    data = PlanInput(
        title="Dinner at Spinasse",
        kind="dining",
        starts_local="2026-09-11T19:00",
        timezone="America/Los_Angeles",
        duration_minutes=90,
    )

    class Model:
        def with_structured_output(self, *args, **kwargs):
            return self

        async def ainvoke(self, messages):
            import json

            context = json.loads(messages[1][1])
            moving = context["message"] == "Push it back an hour"
            if moving:
                assert context["recent_plan_id"] == context["editable_items"][0]["id"]
            return {
                "parsed": Proposal(
                    action="edit" if moving else "add",
                    item_id=UUID(context["recent_plan_id"]) if moving else None,
                    plan=DraftPlan(
                        **data.model_dump(exclude={"starts_local"}),
                        local_date="2026-09-11",
                        local_time="20:00" if moving else "19:00",
                    ),
                ),
                "raw": NS(usage_metadata={}),
            }

    coordinator = ApplicationCoordinator(factory, planning_model=Model())
    await coordinator.persist_message(envelope, thread_id="plan-thread")
    reply = await plan_reply(coordinator, envelope)
    assert "Review this plan" in reply
    choices = await coordinator._whatsapp_choices(envelope, reply)
    async with coordinator._unit_of_work() as uow:
        before = await agenda(uow.repository, tenant.id, user.id, trip.id)
        assert len(before["items"]) == 1
        token = await issue_grant(uow.repository, envelope, trip.id)
    click = envelope.model_copy(
        update={"text": "", "metadata": {"interactive_reply_id": choices[0]["id"]}}
    )
    assert await plan_reply(coordinator, click.model_copy(update={"user_id": other.id})) is None
    # Exercise the runtime's intake -> plan dispatch, not just the plan helper.
    runtime = Runtime(coordinator, graph=None)
    assert "Saved" in await runtime._trip_query_reply(click)
    assert "expired" in await runtime._trip_query_reply(click)
    followup = envelope.model_copy(update={"text": "Push it back an hour"})
    proposal = await runtime._trip_query_reply(followup)
    assert "Review this update" in proposal and "20:00" in proposal
    async with coordinator._unit_of_work() as uow:
        unchanged = await agenda(uow.repository, tenant.id, user.id, trip.id)
        assert next(item for item in unchanged["items"] if item["editable"])[
            "starts_local"
        ].endswith("19:00")
    update_choices = await coordinator._whatsapp_choices(followup, proposal)
    assert "Saved" in await runtime._trip_query_reply(
        envelope.model_copy(
            update={
                "text": "",
                "metadata": {"interactive_reply_id": update_choices[0]["id"]},
            }
        )
    )
    app = create_app(settings=Settings(app_env="test"), coordinator=coordinator)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        assert (await client.get("/itinerary/api")).status_code == 401
        auth = {"Authorization": "Bearer " + token}
        response = await client.get("/itinerary/api", headers=auth)
        assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
        assert "confirmation_code" not in response.text and "tenant_id" not in response.text
        body = response.json()
        assert len(body["live_flights"]) == 1
        live = body["live_flights"][0]
        assert live["trip_item_id"] == str(flight.id)
        assert live["status"] == "delayed"
        assert live["evidence"] == "fresh"
        assert live["flight_number"] == "UA218"
        assert live["delay_minutes"] == 45
        assert live["departure_terminal"] == "2"
        assert live["departure_gate"] == "B12"
        assert live["observed_at"] and live["checked_at"]
        async with factory() as session:
            stale_monitor = await session.get(MonitoringSubscription, monitor.id)
            stale_monitor.last_state_payload = FlightObservation(
                flight_number="UA218",
                observed_at=datetime.now(UTC) - timedelta(minutes=16),
                status="cancelled",
                source="synthetic-flight",
            ).model_dump(mode="json")
            await session.commit()
        stale_response = await client.get("/itinerary/api", headers=auth)
        stale_live = stale_response.json()["live_flights"][0]
        assert stale_live["status"] == "unknown"
        assert stale_live["evidence"] == "stale"
        assert "delay_minutes" not in stale_live
        async with factory() as session:
            mismatched_monitor = await session.get(MonitoringSubscription, monitor.id)
            mismatched_monitor.last_state_payload = FlightObservation(
                flight_number="UA999",
                observed_at=datetime.now(UTC),
                status="scheduled",
                source="synthetic-flight",
            ).model_dump(mode="json")
            await session.commit()
        mismatched_response = await client.get("/itinerary/api", headers=auth)
        mismatched_live = mismatched_response.json()["live_flights"][0]
        assert mismatched_live["status"] == "unknown"
        assert mismatched_live["evidence"] == "invalid"
        assert mismatched_live["reason"] == "flight_identity_mismatch"
        items = body["items"]
        dinner = next(item for item in items if item["editable"])
        update = {
            **data.model_dump(mode="json"),
            "starts_local": "2026-09-11T20:00",
            "expected_revision": dinner["revision"],
        }
        path = "/itinerary/api/items/" + dinner["id"]
        edited = await client.put(path, headers=auth, json=update)
        assert edited.status_code == 200, edited.text
        assert edited.json()["starts_local"].endswith("20:00")
        assert (await client.put(path, headers=auth, json=update)).status_code == 409
        assert (
            await client.put("/itinerary/api/items/" + str(flight.id), headers=auth, json=update)
        ).status_code == 404
        invalid = {
            **data.model_dump(mode="json"),
            "starts_local": "2026-10-01T19:00",
            "request_id": str(uuid4()),
        }
        assert (
            await client.post("/itinerary/api/items", headers=auth, json=invalid)
        ).status_code == 422
        addition = {
            **data.model_dump(mode="json"),
            "title": "Second plan",
            "request_id": str(uuid4()),
        }
        created = await client.post("/itinerary/api/items", headers=auth, json=addition)
        repeated = await client.post("/itinerary/api/items", headers=auth, json=addition)
        assert created.status_code == 200, created.text
        assert repeated.json()["id"] == created.json()["id"]
        assert (
            await client.post(
                "/itinerary/api/items", headers=auth, json={**addition, "title": "Changed retry"}
            )
        ).status_code == 409
        assert (
            await client.post(
                "/itinerary/api/items", headers=auth, json={**addition, "user_id": str(other.id)}
            )
        ).status_code == 422
        ordered_before = await client.get("/itinerary/api", headers=auth)
        assert ordered_before.status_code == 200
        day_items = [
            item
            for item in ordered_before.json()["items"]
            if item["starts_local"] and item["starts_local"].startswith("2026-09-11")
        ]
        reorder = {
            "day": "2026-09-11",
            "item_ids": [item["id"] for item in reversed(day_items)],
            "expected_revision": ordered_before.json()["trip"]["revision"],
            "request_id": str(uuid4()),
        }
        reordered = await client.post("/itinerary/api/reorder", headers=auth, json=reorder)
        assert reordered.status_code == 200, reordered.text
        assert [
            item["id"]
            for item in reordered.json()["items"]
            if item["starts_local"] and item["starts_local"].startswith("2026-09-11")
        ] == reorder["item_ids"]
        repeated_reorder = await client.post("/itinerary/api/reorder", headers=auth, json=reorder)
        assert repeated_reorder.status_code == 200
        assert (
            await client.post(
                "/itinerary/api/reorder",
                headers=auth,
                json={**reorder, "request_id": str(uuid4())},
            )
        ).status_code == 409
        recalculate = {
            **reorder,
            "expected_revision": reordered.json()["trip"]["revision"],
            "request_id": str(uuid4()),
            "recalculate": True,
        }
        recalculated = await client.post("/itinerary/api/reorder", headers=auth, json=recalculate)
        assert recalculated.status_code == 200, recalculated.text
        refreshed_day = [
            item
            for item in recalculated.json()["items"]
            if item["starts_local"] and item["starts_local"].startswith("2026-09-11")
        ]
        assert refreshed_day[0]["starts_local"].endswith("20:00")
        assert refreshed_day[1]["starts_local"].endswith("21:30")
        # Header identities cannot change the trip granted by the capability.
        scoped = await client.get("/itinerary/api", headers={**auth, "X-User-ID": str(other.id)})
        assert scoped.json()["trip"]["id"] == str(trip.id)
        assert (
            await client.get(
                "/itinerary/api", headers={"Authorization": "Bearer " + token[:-1] + "!"}
            )
        ).status_code == 401
        async with coordinator._unit_of_work() as uow:
            with pytest.raises(TenantScopeError):
                await issue_grant(uow.repository, envelope, other_trip.id)
            fresh = await issue_grant(uow.repository, envelope, trip.id)
        owner_view = await client.get("/itinerary/api", headers=auth)
        assert owner_view.status_code == 200
        assert owner_view.json()["personalization"]["version"] == "context-v1"
        owner_auth = {"Authorization": "Bearer " + fresh}
        assert (await client.get("/itinerary/api", headers=owner_auth)).status_code == 200
        share_response = await client.post("/itinerary/api/share", headers=owner_auth, json={})
        assert share_response.status_code == 200, share_response.text
        share_url = share_response.json()["share_url"]
        assert share_url.startswith("http://test/itinerary?trip=" + str(trip.id) + "#share:")
        share_token = share_url.split("#share:", 1)[1]
        shared_auth = {"Authorization": "Bearer share:" + share_token}
        shared = await client.get("/itinerary/api", headers=shared_auth)
        assert shared.status_code == 200, shared.text
        assert shared.json()["trip"]["access_mode"] == "view"
        assert shared.json()["trip"]["can_share"] is False
        assert all(item["editable"] is False for item in shared.json()["items"])
        assert shared.json()["recommendations"] is None
        assert shared.json()["personalization"] is None
        assert shared.json()["live_flights"] is None
        assert (
            await client.post("/itinerary/api/share", headers=shared_auth, json={})
        ).status_code == 403
        from unittest.mock import AsyncMock

        search = AsyncMock(side_effect=AssertionError("The review page must not search"))
        coordinator.recommendation_client = NS(responses=NS(parse=search))
        research = await client.post(
            "/itinerary/api/recommendations",
            headers={"Authorization": "Bearer " + fresh},
            json={"query": "A relaxed afternoon"},
        )
        assert research.status_code == 409
        assert "WhatsApp" in research.json()["detail"]
        search.assert_not_awaited()
        # Recommendations produced by the conversation remain scoped and expiring in the editor.
        recent = {
            "trip_id": str(trip.id),
            "expires_at": "2099-01-01T00:00:00+00:00",
            "options": [{"title": "Cafe", "source_url": "https://example.com/cafe"}],
        }
        async with coordinator._unit_of_work() as uow:
            row = await uow.repository.session.get(Conversation, UUID(fresh.split(".")[0]))
            row.metadata_json = {**row.metadata_json, "recommendation_options": recent}
        refreshed = await client.get("/itinerary/api", headers={"Authorization": "Bearer " + fresh})
        assert refreshed.json()["recommendations"]["options"] == recent["options"]
        async with coordinator._unit_of_work() as uow:
            row = await uow.repository.session.get(Conversation, UUID(fresh.split(".")[0]))
            recent = row.metadata_json["recommendation_options"]
            row.metadata_json = {
                **row.metadata_json,
                "recommendation_options": {**recent, "trip_id": str(other_trip.id)},
            }
        assert (
            await client.get("/itinerary/api", headers={"Authorization": "Bearer " + fresh})
        ).json()["recommendations"] is None
        async with coordinator._unit_of_work() as uow:
            row = await uow.repository.session.get(Conversation, UUID(fresh.split(".")[0]))
            row.metadata_json = {
                **row.metadata_json,
                "recommendation_options": {**recent, "expires_at": "2020-01-01T00:00:00+00:00"},
            }
        assert (
            await client.get("/itinerary/api", headers={"Authorization": "Bearer " + fresh})
        ).json()["recommendations"] is None
        assert (
            await client.post(
                "/itinerary/api/recommendations",
                headers={"Authorization": "Bearer " + fresh},
                json={"query": "A relaxed afternoon"},
            )
        ).status_code == 409
        async with coordinator._unit_of_work() as uow:
            from vayca_agent.db.models import TripAccessSession
            from vayca_agent.services.social import resolve_access_session

            access = await resolve_access_session(uow.repository, fresh)
            session = await uow.repository.session.get(TripAccessSession, access["session_id"])
            session.revoked_at = datetime.now(UTC)
        assert (
            await client.get("/itinerary/api", headers={"Authorization": "Bearer " + fresh})
        ).status_code == 401
    restarted = ApplicationCoordinator(factory)
    result = await plan_reply(restarted, envelope.model_copy(update={"text": "show my itinerary"}))
    assert "20:00" in result and "Dinner" in result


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
            return SimpleNamespace(accepted=True, external_message_id="delivery-check-reply")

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
    # Delivery failures are now durable outcomes, not exceptions that lose the reply intent.
    await coordinator.send_message_text(
        outbound.model_copy(update={"external_message_id": "delivery-failure"}), "reply"
    )
    report = await coordinator.get_telemetry(tenant.id, user.id)
    statuses = [e["details"].get("status") for e in report["events"]]
    assert {"provider_accepted", "provider_rejected"} <= set(statuses)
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
@pytest.mark.parametrize(
    "case", ["undated-number", "different-route", "ambiguous-dates", "unique-connection"]
)
async def test_uncertain_photo_does_not_overwrite_or_silently_join_trip(engine, case):
    factory = create_session_factory(engine)
    async with factory() as session:
        repo = Repository(session)
        tenant = await repo.create_tenant("matching", "Matching")
        user = await repo.create_user(tenant.id, display_name="Traveler")
        other = await repo.create_user(tenant.id, display_name="Other traveler")
        trip = await repo.create_trip(
            tenant.id,
            owner_user_id=user.id,
            name="Atlanta",
            destination="ATL",
            starts_on=date(2026, 9, 24),
            ends_on=date(2026, 9, 26),
        )
        other_trip = await repo.create_trip(
            tenant.id,
            owner_user_id=other.id,
            name="Private",
            destination="ATL",
            starts_on=date(2026, 9, 24),
            ends_on=date(2026, 9, 26),
        )
        for target in (trip, other_trip):
            for day in [25, 26] if case == "ambiguous-dates" and target.id == trip.id else [25]:
                await repo.create_trip_item(
                    tenant.id,
                    trip_id=target.id,
                    kind=TripItemKind.FLIGHT,
                    title="DL681",
                    external_id="DL681",
                    starts_at=datetime(2026, 9, day, 6, 30, tzinfo=UTC),
                    ends_at=datetime(2026, 9, day, 11, 5, tzinfo=UTC),
                    metadata={"departure_airport": "SFO", "arrival_airport": "ATL"},
                )
        await session.commit()
    coordinator = ApplicationCoordinator(factory)
    envelope = IncomingEnvelope(
        tenant_id=tenant.id,
        user_id=user.id,
        channel=Channel.WHATSAPP,
        provider="whatsapp",
        external_message_id="matching-photo",
        external_thread_id="matching-owner",
        sender="15555550123",
        timestamp=datetime(2026, 9, 1, tzinfo=UTC),
        text="",
    )
    row, _ = await coordinator.persist_message(envelope, thread_id="matching-owner")
    extraction = ReservationExtraction(
        kind=TripItemKind.FLIGHT,
        external_id="DL1571",
        departure_airport="ATL",
        arrival_airport="STL",
        departure_time_local="8:20 AM",
        arrival_time_local="9:00 AM",
    )
    if case in {"undated-number", "different-route"}:
        extraction = ReservationExtraction(
            kind=TripItemKind.FLIGHT,
            external_id="DL681",
            departure_airport="SFO",
            arrival_airport="SEA" if case == "different-route" else "ATL",
            departure_date=date(2026, 9, 24) if case == "different-route" else None,
        )
    result = await coordinator.record_attachment_extraction(
        envelope,
        row.id,
        0,
        MessageAttachment(filename="flight.jpg", content_type="image/jpeg"),
        extraction,
    )
    restarted = ApplicationCoordinator(factory)
    if case == "unique-connection":
        assert result["trip_id"] == str(trip.id)
        assert not result.get("needs_confirmation")
    else:
        assert result["needs_confirmation"]
        assert result["trip_id"] is None
        question = await restarted.pending_trip_question(envelope)
        assert ("separate trip" if case == "different-route" else "What date") in question
        assert "Private" not in question
        assert (
            await restarted.pending_trip_question(envelope.model_copy(update={"user_id": other.id}))
            is None
        )
    async with factory() as session:
        repo = Repository(session)
        items = await repo.list_trip_items(tenant.id, trip.id)
        assert len(items) == (2 if case in {"unique-connection", "ambiguous-dates"} else 1)
        originals = [item for item in items if item.external_id == "DL681"]
        assert all(item.metadata_json["arrival_airport"] == "ATL" for item in originals)
        assert all(item.starts_at is not None for item in originals)
        assert len(await repo.list_trip_items(tenant.id, other_trip.id)) == 1
        if case == "unique-connection":
            connection = next(item for item in items if item.external_id == "DL1571")
            assert connection.starts_at == datetime(2026, 9, 25, 12, 20, tzinfo=UTC)
            assert connection.metadata_json["date_inferred"] is True


@pytest.mark.asyncio
async def test_current_photo_review_does_not_resurrect_an_older_trip_flow(engine):
    factory = create_session_factory(engine)
    async with factory() as session:
        repo = Repository(session)
        tenant = await repo.create_tenant("review-context", "Review context")
        user = await repo.create_user(tenant.id, display_name="Traveler")
        trip = await repo.create_trip(
            tenant.id,
            owner_user_id=user.id,
            name="St Louis",
            destination="STL",
            starts_on=date(2026, 9, 25),
            ends_on=date(2026, 9, 28),
        )
        await session.commit()

    coordinator = ApplicationCoordinator(factory)
    base = IncomingEnvelope(
        tenant_id=tenant.id,
        user_id=user.id,
        channel=Channel.WHATSAPP,
        provider="whatsapp",
        external_message_id="review-context-base",
        external_thread_id="review-context-thread",
        sender="15555550123",
        text="",
        attachments=[MessageAttachment(filename="flight.jpg", content_type="image/jpeg")],
        timestamp=datetime(2026, 9, 1, tzinfo=UTC),
    )
    old = base.model_copy(update={"external_message_id": "old-flight", "envelope_id": uuid4()})
    current = base.model_copy(
        update={
            "external_message_id": "current-flight",
            "envelope_id": uuid4(),
            "timestamp": datetime(2026, 9, 2, tzinfo=UTC),
        }
    )
    old_row, _ = await coordinator.persist_message(old, thread_id=old.external_thread_id)
    current_row, _ = await coordinator.persist_message(
        current, thread_id=current.external_thread_id
    )

    def pending(extraction):
        return {
            "pending_trip_assignment": {
                "attachment_index": 0,
                "segment_index": 0,
                "candidate_ids": [str(trip.id)],
                "extraction": extraction.model_dump(mode="json"),
            }
        }

    old_extraction = ReservationExtraction(
        kind=TripItemKind.FLIGHT,
        external_id="AA1725",
        departure_airport="ORD",
        arrival_airport="PHL",
        departure_date=date(2026, 10, 13),
    )
    current_extraction = ReservationExtraction(
        kind=TripItemKind.FLIGHT,
        external_id="AA1739",
        departure_airport="PHL",
        arrival_airport="STL",
        departure_date=date(2026, 9, 25),
    )
    async with factory() as session:
        old_message = await session.get(Message, old_row.id)
        current_message = await session.get(Message, current_row.id)
        old_message.metadata_json = pending(old_extraction)
        current_message.metadata_json = pending(current_extraction)
        conversation = await session.get(Conversation, current_message.conversation_id)
        conversation.metadata_json = {
            "pending_trip_creation": {"destination": "Chicago", "awaiting": "dates"}
        }
        await session.commit()

    question = await coordinator.pending_trip_question(
        current,
        message_ids=[current_row.id],
        activate=True,
    )
    assert "AA1739" in question
    assert "AA1725" not in question
    assert await coordinator.pending_trip_question(current, message_ids=[]) is None

    confirm = current.model_copy(
        update={"text": "Confirm", "external_message_id": "confirm-flight"}
    )
    state = await Runtime(coordinator, None)._turn_state_metadata(confirm)
    assert state["pending_trip_assignment"]["extraction"]["external_id"] == "AA1739"
    assert decide_turn(confirm.text, state).route == "flight_assignment"
    reply = await coordinator.intake_reply(confirm)
    assert "AA1739" in reply
    assert "AA1725" not in reply
    assert "Chicago" not in reply

    saved = await coordinator.intake_reply(
        current.model_copy(
            update={
                "text": "trip 1",
                "external_message_id": "select-current-flight",
                "envelope_id": uuid4(),
            }
        )
    )
    assert "selected trip" in saved
    assert "AA1725" not in saved
    assert "AA1725" in await coordinator.pending_trip_question(current)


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
    assert "Do you want me to remind you" in answer
    assert "Got it" in await coordinator.intake_reply(envelope.model_copy(update={"text": "yes"}))
    async with factory() as session:
        repo = Repository(session)
        assert (await repo.get_user(tenant.id, user.id)).home_airport == "SFO"
        assert (await repo.get_user(tenant.id, other.id)).home_airport is None
        conversation = (await session.execute(select(Conversation))).scalar_one()
        assert conversation.metadata_json["reminder_delivery_enabled"] is True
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
    await coordinator.send_message_text(envelope, greeting)  # replay retains the original token
    response = {
        "form": "vayca_onboarding_v1",
        "flow_token": token,
        "travel_interests": "food, museums, and hikes",
        "travel_pace": "balanced",
        "food_preferences": "vegetarian",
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
    incomplete = submitted.model_copy(
        update={
            "metadata": {"flow_response": {**response, "travel_interests": "", "travel_pace": ""}}
        }
    )
    assert "Reopen setup" in await coordinator.intake_reply(incomplete)
    completion = await coordinator.intake_reply(submitted)
    assert "Reminders are on" in completion
    assert "recommend places" in completion
    await coordinator.send_message_text(envelope, greeting)  # replay cannot reactivate consumption
    assert "isn't yours" in await coordinator.intake_reply(submitted)  # token is single-use
    async with factory() as session:
        conversation = (await session.execute(select(Conversation))).scalar_one()
        assert conversation.metadata_json["reminders_opt_in"] is True
        assert conversation.metadata_json["reminder_delivery_enabled"] is True
        assert conversation.metadata_json["onboarding_completed"] is True
        assert (await Repository(session).get_user(tenant.id, user.id)).home_airport == "SEA"
        assert (await Repository(session).get_user(tenant.id, other.id)).home_airport is None
        preferences = {
            row.preference_key: row.value["text"]
            for row in await session.scalars(
                select(Preference).where(Preference.user_id == user.id)
            )
        }
        assert preferences["travel_interests"] == "food, museums, and hikes"
        assert preferences["travel_pace"] == "balanced"
        assert preferences["food_preferences"] == "vegetarian"
    assert "updates are on" in await coordinator.intake_reply(
        envelope.model_copy(update={"text": "start reminders"})
    )
    async with factory() as session:
        conversation = (await session.execute(select(Conversation))).scalar_one()
        assert conversation.metadata_json["reminder_delivery_enabled"] is True
    assert "reminders are off" in await coordinator.intake_reply(
        envelope.model_copy(update={"text": "STOP"})
    )
    async with factory() as session:
        conversation = (await session.execute(select(Conversation))).scalar_one()
        assert conversation.metadata_json["reminders_opt_in"] is False


@pytest.mark.asyncio
async def test_planning_request_preempts_active_trip_assignment(engine, monkeypatch):
    factory = create_session_factory(engine)
    async with factory() as session:
        repo = Repository(session)
        tenant = await repo.create_tenant("planning-assignment", "Planning assignment")
        user = await repo.create_user(tenant.id, display_name="Traveler")
        await session.commit()

    coordinator = ApplicationCoordinator(factory)
    envelope = IncomingEnvelope(
        tenant_id=tenant.id,
        user_id=user.id,
        channel=Channel.WHATSAPP,
        provider="whatsapp",
        external_message_id="plan-amsterdam",
        external_thread_id="planning-assignment-thread",
        sender="15555550123",
        timestamp=datetime.now(UTC),
        text="Plan a new trip to Amsterdam",
    )
    await coordinator.persist_message(envelope, thread_id=envelope.external_thread_id)
    claim = uuid4()
    work_id = uuid4()
    now = datetime.now(UTC)
    async with factory() as session:
        session.add(
            InboundWork(
                id=work_id,
                tenant_id=tenant.id,
                user_id=user.id,
                provider="whatsapp",
                webhook_id="active-flight-assignment",
                source_key="active-flight-assignment",
                envelope=envelope.model_dump(mode="json"),
                thread_id=envelope.external_thread_id,
                status="running",
                stage="acting",
                attempts=1,
                available_at=now,
                lease_expires_at=now + timedelta(minutes=5),
                claim_token=claim,
                result={"assignment": {"message_id": str(uuid4())}},
            )
        )
        await session.commit()

    async def unexpected_assignment(*_args):
        raise AssertionError("flight assignment consumed a planning request")

    monkeypatch.setattr(ApplicationCoordinator, "_finish_trip_assignment", unexpected_assignment)
    token = active_inbox.set((tenant.id, user.id, work_id, claim))
    try:
        reply = await Runtime(coordinator, None)._trip_query_reply(envelope)
    finally:
        active_inbox.reset(token)
    assert "What start and end dates" in reply


@pytest.mark.asyncio
async def test_ignored_flight_stays_ignored_before_new_trip_planning(engine):
    factory = create_session_factory(engine)
    async with factory() as session:
        repo = Repository(session)
        tenant = await repo.create_tenant("ignored-flight", "Ignored flight")
        user = await repo.create_user(tenant.id, display_name="Traveler")
        await repo.create_trip(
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
        external_message_id="flight-photo",
        external_thread_id="ignored-flight-thread",
        sender="15555550123",
        timestamp=datetime.now(UTC),
        text="",
    )
    row, _ = await coordinator.persist_message(envelope, thread_id=envelope.external_thread_id)
    attachment = MessageAttachment(filename="flight.jpg", content_type="image/jpeg")
    extraction = ReservationExtraction(
        kind=TripItemKind.FLIGHT,
        external_id="DL0681",
        departure_airport="SFO",
        arrival_airport="ATL",
        departure_date=date(2026, 10, 4),
    )
    result = await coordinator.record_attachment_extraction(
        envelope, row.id, 0, attachment, extraction
    )
    assert result["needs_confirmation"] is True

    ignored = await coordinator.intake_reply(
        envelope.model_copy(
            update={"text": "ignore this flight", "external_message_id": "ignore-flight"}
        )
    )
    assert ignored == "Okay, I'll ignore that flight. It won't be added to a trip."
    assert await coordinator.pending_trip_question(envelope) is None

    replayed = await coordinator.record_attachment_extraction(
        envelope, row.id, 0, attachment, extraction
    )
    assert replayed["ignored"] is True
    assert await coordinator.pending_trip_question(envelope) is None

    plan = envelope.model_copy(
        update={
            "text": "Plan a new trip to Amsterdam",
            "external_message_id": "plan-amsterdam",
            "envelope_id": uuid4(),
        }
    )
    await coordinator.persist_message(plan, thread_id=plan.external_thread_id)
    reply = await Runtime(coordinator, None)._trip_query_reply(plan)
    assert "What start and end dates" in reply


@pytest.mark.asyncio
async def test_reminder_reply_wins_over_pending_trip_assignment(engine):
    factory = create_session_factory(engine)
    async with factory() as session:
        repo = Repository(session)
        tenant = await repo.create_tenant("reminder-pending", "Reminder pending")
        user = await repo.create_user(tenant.id, display_name="Traveler")
        await repo.create_trip(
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
        external_message_id="booking-photo",
        external_thread_id="reminder-pending-thread",
        sender="15555550123",
        timestamp=datetime.now(UTC),
        text="",
    )
    row, _ = await coordinator.persist_message(envelope, thread_id=envelope.external_thread_id)

    first_greeting = await coordinator.intake_reply(
        envelope.model_copy(update={"text": "Hi Vayca", "external_message_id": "greeting-one"})
    )
    assert "What do you enjoy" in first_greeting
    pace_prompt = await coordinator.intake_reply(
        envelope.model_copy(
            update={
                "text": "Food, museums, and hiking",
                "external_message_id": "onboarding-interests",
            }
        )
    )
    assert "What pace" in pace_prompt
    completed_onboarding = await coordinator.intake_reply(
        envelope.model_copy(update={"text": "balanced", "external_message_id": "onboarding-pace"})
    )
    assert "What's your home airport" in completed_onboarding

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

    second_greeting = await coordinator.intake_reply(
        envelope.model_copy(update={"text": "Hi Vayca", "external_message_id": "greeting-two"})
    )
    assert "Do you want me to remind you" in second_greeting
    assert "What's your home airport" not in second_greeting

    reply = await coordinator.intake_reply(
        envelope.model_copy(update={"text": "yes", "external_message_id": "reminder-yes"})
    )
    assert "Got it" in reply
    assert "Saved YES" not in reply

    async with factory() as session:
        saved_user = await Repository(session).get_user(tenant.id, user.id)
        conversation = (await session.execute(select(Conversation))).scalar_one()
        assert saved_user.home_airport is None
        assert conversation.metadata_json["reminders_opt_in"] is True
        assert conversation.metadata_json["reminder_delivery_enabled"] is True
        assert conversation.metadata_json["awaiting_reminder_preference"] is False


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
    assert "does not enable" in await ask(
        own, "Set my quiet hours to 22:00-07:00 America/Los_Angeles"
    )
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
        await repo.create_channel_identity(
            tenant.id,
            provider="whatsapp",
            channel=Channel.WHATSAPP,
            external_identity="+15555550123",
            user_id=user.id,
        )
        await session.commit()

    class FakeAttachmentService:
        async def capture(self, attachment, *, storage_key, content=None):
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
        queued = await runtime.process_webhook(
            provider="loopmessage",
            webhook_id=f"delivery-{index}",
            payload={"event": "message_inbound"},
            envelope=envelope,
            thread_id=envelope.external_thread_id,
        )
        from vayca_agent.db.models import InboundWork
        from vayca_agent.services.inbox import process

        assert queued["status"] == "queued"
        assert await process(runtime, tenant.id, UUID(queued["work_id"])) == "completed"
        async with factory() as session:
            work = await session.get(InboundWork, UUID(queued["work_id"]))
            results.append({"attachments": [work.result["media"]["0"]["segments"]["0"]["result"]]})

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


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "scope",
    [
        "standalone",
        "owned",
        "quiet",
        "invalid_quiet",
        "cooldown",
        "send_valid",
        "send_opt_out",
        "send_paused",
        "send_owner",
        "send_recipient",
        "send_item",
        "send_stale",
        "send_future",
        "send_superseded",
        "send_replay",
        "send_legacy",
        "send_invalid",
        "send_refreshed",
        "send_deleted",
        "send_relinked",
        "send_user",
        "send_tenant",
        "send_retry",
        "send_lock_wait",
        "send_window_closed",
        "send_window_missing",
        "send_window_outbound",
        "send_window_future",
        "send_window_peer",
        "send_window_sender",
        "send_window_internal",
        "send_window_retry",
        "send_template_unverified",
        "other_owner",
        "other_trip",
        "missing_item",
        "malformed_item",
        "different_flight",
        "not_flight",
        "paused",
    ],
)
async def test_opted_in_flight_alert_is_outbox_idempotent(
    engine: AsyncEngine, scope, monkeypatch
) -> None:
    factory = create_session_factory(engine)
    now = datetime.now(UTC)
    async with factory() as session:
        repo = Repository(session)
        tenant = await repo.create_tenant("flight-alerts", "Flight alerts")
        user = await repo.create_user(tenant.id, display_name="Traveler")
        other = await repo.create_user(tenant.id, display_name="Other traveler")
        trip = await repo.create_trip(
            tenant.id,
            owner_user_id=user.id,
            name="Monitored trip",
            starts_on=date(2026, 9, 2),
            ends_on=date(2026, 9, 3),
        )
        other_trip = await repo.create_trip(
            tenant.id,
            owner_user_id=user.id,
            name="Other trip",
            starts_on=date(2026, 9, 2),
            ends_on=date(2026, 9, 3),
        )
        item = await repo.create_trip_item(
            tenant.id,
            trip_id=trip.id,
            kind=TripItemKind.FLIGHT,
            title="UA218",
            external_id="UA 218",
        )
        identity = await repo.create_channel_identity(
            tenant.id,
            provider="whatsapp",
            channel=Channel.WHATSAPP,
            external_identity="+15555550123",
            user_id=user.id,
        )
        conversation = await repo.create_conversation(
            tenant.id,
            owner_user_id=user.id,
            channel_identity_id=identity.id,
            provider="whatsapp",
            channel=Channel.WHATSAPP,
            external_thread_id="+15555550123",
            metadata={"reminder_delivery_enabled": True},
        )
        inbound = await repo.append_message(
            tenant.id,
            conversation_id=conversation.id,
            text="Monitor my flight",
            sender=identity.external_identity,
            sender_user_id=user.id,
            provider="whatsapp",
            channel=Channel.WHATSAPP,
            occurred_at=now - timedelta(hours=1),
        )
        subscription = await repo.create_monitoring_subscription(
            tenant.id,
            provider="aerodatabox",
            subject="UA218#2026-09-02",
            user_id=user.id,
            trip_id=None if scope == "standalone" else trip.id,
            metadata={"trip_item_id": str(item.id)},
        )
        if scope == "other_owner":
            trip.owner_user_id = other.id
        elif scope == "other_trip":
            item.trip_id = other_trip.id
        elif scope == "missing_item":
            await session.delete(item)
        elif scope == "malformed_item":
            subscription.metadata_json = {"trip_item_id": "invalid"}
        elif scope == "different_flight":
            item.external_id = "UA999"
        elif scope == "not_flight":
            item.kind = TripItemKind.HOTEL
        elif scope == "paused":
            subscription.status = "paused"
        if scope in {"quiet", "invalid_quiet"}:
            clock = datetime.now(UTC)
            start = (clock - timedelta(hours=1)).strftime("%H:%M")
            end = (clock + timedelta(hours=1)).strftime("%H:%M")
            await repo.set_preference(
                tenant.id,
                user_id=user.id,
                preference_key="quiet_hours",
                value={
                    "text": f"{start}–{end} UTC" if scope == "quiet" else "invalid",
                    "confirmed": True,
                },
                source="user_explicit",
            )
        await repo.record_monitoring_observation(
            tenant.id,
            subscription_id=subscription.id,
            status="scheduled",
            source="aerodatabox",
            payload={"status": "scheduled", "delay_minutes": 0},
            fingerprint="before",
            observed_at=now,
        )
        await session.commit()

    current = FlightObservation(
        flight_number="UA218",
        observed_at=now,
        status="delayed",
        delay_minutes=45,
        source="aerodatabox",
    )
    change = MonitorChange(
        tenant_id=tenant.id,
        subscription_id=subscription.id,
        provider="aerodatabox",
        subject=subscription.subject,
        changed=True,
        fingerprint="after",
        observation=current,
        status=current.status,
        observed_at=now,
        previous_payload={"status": "scheduled", "delay_minutes": 0},
        state_sequence=1,
    )
    async with factory() as session, session.begin():
        canonical = await session.get(MonitoringSubscription, subscription.id)
        canonical.last_state_sequence = 1
        canonical.last_state_fingerprint = "after"
        canonical.last_state_payload = current.model_dump(mode="json")
    notifier = FlightAlertNotifier(factory)
    allowed = scope in {"standalone", "owned", "quiet", "cooldown"} or scope.startswith("send_")
    if scope == "invalid_quiet":
        with pytest.raises(ValueError):
            await notifier.notify(change)
    else:
        assert await notifier.notify(change) is allowed
        assert await notifier.notify(change) is False

    async with factory() as session:
        deliveries = list(await session.scalars(select(OutboundDelivery)))
        observations = list(await session.scalars(select(MonitoringObservation)))
        audits = list(
            await session.scalars(
                select(AuditLog).where(AuditLog.event_type == "agent.flight_alert_queued")
            )
        )
    assert len(deliveries) == int(allowed)
    if allowed:
        assert deliveries[0].message["text"].startswith("Vayca alert: flight UA218")
    assert len(observations) == 1
    assert len(audits) == int(allowed)
    if scope.startswith("send_"):
        from vayca_agent.services.outbox import dispatch

        if scope == "send_lock_wait":
            from vayca_agent.services import flight_alerts

            original = flight_alerts._alert_recipient

            class AfterLockWait(datetime):
                @classmethod
                def now(cls, tz=None):
                    return now + timedelta(minutes=16)

            async def delayed_recipient(repo, subscription):
                identity = await original(repo, subscription)
                monkeypatch.setattr(flight_alerts, "datetime", AfterLockWait)
                return identity

            monkeypatch.setattr(flight_alerts, "_alert_recipient", delayed_recipient)
        if scope in {"send_retry", "send_window_retry"}:
            from types import SimpleNamespace

            import httpx

            async def connect_failure(message):
                raise httpx.ConnectError("synthetic connection failure")

            assert (
                await dispatch(
                    factory,
                    ChannelRegistry({"whatsapp": SimpleNamespace(send=connect_failure)}),
                    tenant.id,
                    deliveries[0].id,
                )
                == "retry"
            )
        async with factory() as session, session.begin():
            canonical = await session.get(MonitoringSubscription, subscription.id)
            queued = await session.get(OutboundDelivery, deliveries[0].id)
            if scope in {"send_opt_out", "send_retry"}:
                conversation = await session.scalar(select(Conversation))
                conversation.metadata_json = {"reminder_delivery_enabled": False}
                queued.available_at = datetime.now(UTC)
            elif scope == "send_paused":
                canonical.status = "paused"
            elif scope == "send_owner":
                linked_trip = await session.get(type(trip), trip.id)
                linked_trip.owner_user_id = other.id
            elif scope == "send_recipient":
                channel_identity = await session.get(type(identity), identity.id)
                channel_identity.external_identity = "+15555550999"
            elif scope == "send_item":
                linked_item = await session.get(type(item), item.id)
                linked_item.external_id = "UA999"
            elif scope in {"send_stale", "send_future"}:
                evidence_at = now + timedelta(minutes=-16 if scope == "send_stale" else 6)
                canonical.last_state_payload = {
                    **canonical.last_state_payload,
                    "last_updated": evidence_at.isoformat(),
                    "fetched_at": datetime.now(UTC).isoformat(),
                }
            elif scope in {"send_superseded", "send_replay"}:
                canonical.last_state_sequence = 3
                if scope == "send_superseded":
                    canonical.last_state_fingerprint = "new-state"
            elif scope == "send_legacy":
                queued.message = {
                    **queued.message,
                    "metadata": {
                        k: v
                        for k, v in queued.message["metadata"].items()
                        if k != "flight_alert_version"
                    },
                }
            elif scope == "send_invalid":
                canonical.last_state_payload = {}
            elif scope == "send_refreshed":
                canonical.last_state_payload = {
                    **canonical.last_state_payload,
                    "observed_at": (now - timedelta(hours=1)).isoformat(),
                    "last_updated": datetime.now(UTC).isoformat(),
                }
            elif scope == "send_deleted":
                await session.delete(canonical)
            elif scope == "send_relinked":
                canonical.trip_id = other_trip.id
            elif scope == "send_user":
                canonical.user_id = other.id
            elif scope == "send_tenant":
                queued.message = {**queued.message, "tenant_id": str(uuid4())}
            elif scope.startswith("send_window_"):
                message = await session.get(type(inbound), inbound.id)
                if scope == "send_window_missing":
                    await session.delete(message)
                elif scope in {"send_window_closed", "send_window_retry"}:
                    message.occurred_at = now - timedelta(hours=24)
                    queued.available_at = datetime.now(UTC)
                elif scope == "send_window_outbound":
                    message.direction = "outbound"
                elif scope == "send_window_future":
                    message.occurred_at = now + timedelta(minutes=1)
                elif scope == "send_window_peer":
                    message.sender_user_id = other.id
                elif scope == "send_window_sender":
                    message.sender = "+15555550999"
                elif scope == "send_window_internal":
                    message.provider = "internal"
            elif scope == "send_template_unverified":
                queued.message = {
                    **queued.message,
                    "metadata": {
                        **queued.message["metadata"],
                        "whatsapp_template": {"name": "not_verified"},
                    },
                }
        console = ConsoleChannelAdapter()
        channels = ChannelRegistry({"whatsapp": console})
        valid = scope in {"send_valid", "send_refreshed"}
        expected = "accepted" if valid else "failed"
        assert await dispatch(factory, channels, tenant.id, deliveries[0].id) == expected
        assert await dispatch(factory, channels, tenant.id, deliveries[0].id) == expected
        assert len(console.messages) == int(valid)
        async with factory() as session:
            queued = await session.get(OutboundDelivery, deliveries[0].id)
            assert queued.attempts == int(valid or scope in {"send_retry", "send_window_retry"})
            if not valid:
                assert queued.last_error_code.startswith("FLIGHT_ALERT_")
                if scope.startswith("send_window_"):
                    assert queued.last_error_code == "FLIGHT_ALERT_WHATSAPP_TEMPLATE_REQUIRED"
                if scope == "send_template_unverified":
                    assert queued.last_error_code == "FLIGHT_ALERT_WHATSAPP_TEMPLATE_UNVERIFIED"
    if scope == "invalid_quiet":
        async with factory() as session, session.begin():
            current_subscription = await session.get(MonitoringSubscription, subscription.id)
            assert "last_delay_alert_available_at" not in current_subscription.metadata_json
            await Repository(session).set_preference(
                tenant.id,
                user_id=user.id,
                preference_key="quiet_hours",
                value={"text": "00:00–00:00 UTC", "confirmed": True},
                source="user_explicit",
            )
        assert await notifier.notify(change)
    if scope in {"quiet", "cooldown"}:
        from dataclasses import replace

        from vayca_agent.services.outbox import dispatch, drain_once

        console = ConsoleChannelAdapter()
        channels = ChannelRegistry({"whatsapp": console})
        if scope == "quiet":
            assert deliveries[0].available_at > datetime.now(UTC) + timedelta(minutes=50)
            assert await drain_once(factory, channels, tenant.id) == {}
            assert console.messages == []
            assert deliveries[0].expires_at <= datetime.now(UTC) + timedelta(hours=23)
            async with factory() as session, session.begin():
                expired = await session.get(OutboundDelivery, deliveries[0].id)
                expired.expires_at = datetime.now(UTC) - timedelta(seconds=1)
            assert await dispatch(factory, channels, tenant.id, deliveries[0].id) == "expired"
            assert console.messages == []
        else:
            assert await drain_once(factory, channels, tenant.id) == {"accepted": 1}
            next_change = replace(change, fingerprint="second", state_sequence=2)
            assert await notifier.notify(next_change)
            assert not await notifier.notify(next_change)
            async with factory() as session:
                queued = list(
                    await session.scalars(
                        select(OutboundDelivery).order_by(OutboundDelivery.available_at)
                    )
                )
            assert len(queued) == 2
            assert queued[1].available_at == deliveries[0].available_at + timedelta(minutes=5)
            cancelled = replace(
                change,
                fingerprint="cancel",
                state_sequence=3,
                observation=current.model_copy(update={"cancelled": True, "status": "cancelled"}),
            )
            async with factory() as session, session.begin():
                canonical = await session.get(MonitoringSubscription, subscription.id)
                canonical.last_state_sequence = 3
                canonical.last_state_fingerprint = "cancel"
                canonical.last_state_payload = cancelled.observation.model_dump(mode="json")
            assert await notifier.notify(cancelled)
            assert await drain_once(factory, channels, tenant.id) == {"accepted": 1}
            assert len(console.messages) == 2


@pytest.mark.asyncio
async def test_synthetic_flight_monitor_replay_is_atomic_and_no_send(engine: AsyncEngine) -> None:
    from vayca_agent.providers.fake import FakeFlightProvider
    from vayca_agent.providers.registry import ProviderRegistry
    from vayca_agent.services.outbox import drain_once
    from vayca_agent.workers.monitor import MonitorWorker

    factory = create_session_factory(engine)
    now = datetime.now(UTC)
    async with factory() as session:
        repo = Repository(session)
        tenant = await repo.create_tenant("synthetic-flight-monitor", "Synthetic flight monitor")
        user = await repo.create_user(tenant.id, display_name="Synthetic traveler")
        identity = await repo.create_channel_identity(
            tenant.id,
            provider="whatsapp",
            channel=Channel.WHATSAPP,
            external_identity="+15555550124",
            user_id=user.id,
        )
        conversation = await repo.create_conversation(
            tenant.id,
            owner_user_id=user.id,
            channel_identity_id=identity.id,
            provider="whatsapp",
            channel=Channel.WHATSAPP,
            external_thread_id="synthetic-flight-monitor",
            metadata={"reminder_delivery_enabled": True},
        )
        await repo.append_message(
            tenant.id,
            conversation_id=conversation.id,
            text="Monitor my flight",
            sender=identity.external_identity,
            sender_user_id=user.id,
            provider="whatsapp",
            channel=Channel.WHATSAPP,
            occurred_at=now,
        )
        subscription = await repo.create_monitoring_subscription(
            tenant.id,
            provider="fake",
            subject="UA218#2026-09-02",
            user_id=user.id,
            interval_seconds=1,
            next_check_at=now,
        )
        await session.commit()

    def flight(gate: str, observed_at: datetime) -> FlightObservation:
        return FlightObservation(
            flight_number="UA218",
            observed_at=observed_at,
            status="scheduled",
            departure_at=datetime(2026, 9, 2, 18, 0, tzinfo=UTC),
            departure_gate=gate,
            source="synthetic-flight",
        )

    provider = FakeFlightProvider({"UA218": flight("A4", now)})
    registry = ProviderRegistry()
    registry.register("flight", "fake", provider)
    notifier = FlightAlertNotifier(factory)
    worker = MonitorWorker(factory, registry, on_change=notifier.notify)

    assert (await worker.poll_once(tenant.id, at=now))[0].changed is False
    provider.observations["UA218"] = flight("A4", now + timedelta(minutes=1))
    assert (await worker.poll_once(tenant.id, at=now + timedelta(seconds=1)))[0].changed is False

    provider.observations["UA218"] = flight("B12", now + timedelta(minutes=2))

    async def fail_callback(change, repo):
        del change, repo
        raise RuntimeError("synthetic callback failure")

    with pytest.raises(RuntimeError, match="synthetic callback failure"):
        await MonitorWorker(factory, registry, on_change=fail_callback).poll_subscription(
            tenant.id, subscription.id, at=now + timedelta(seconds=2)
        )

    async with factory() as session:
        assert len(list(await session.scalars(select(MonitoringObservation)))) == 1
        assert len(list(await session.scalars(select(OutboundDelivery)))) == 0
        rolled_back = await session.scalar(
            select(type(subscription)).where(
                type(subscription).tenant_id == tenant.id,
                type(subscription).id == subscription.id,
            )
        )
        assert rolled_back.last_state_payload["departure_gate"] == "A4"

    assert (
        await worker.poll_subscription(tenant.id, subscription.id, at=now + timedelta(seconds=2))
    ).changed is True
    provider.observations["UA218"] = flight("B12", now + timedelta(minutes=3))
    assert (
        await worker.poll_subscription(tenant.id, subscription.id, at=now + timedelta(seconds=3))
    ).changed is False
    provider.observations["UA218"] = flight("A4", now + timedelta(minutes=4))
    assert (
        await worker.poll_subscription(tenant.id, subscription.id, at=now + timedelta(seconds=4))
    ).changed is True
    provider.observations.pop("UA218")
    unavailable = await worker.poll_subscription(
        tenant.id, subscription.id, at=now + timedelta(seconds=5)
    )
    assert unavailable.changed is False and unavailable.observation is None

    async with factory() as session, session.begin():
        current = await session.scalar(
            select(MonitoringSubscription).where(
                MonitoringSubscription.tenant_id == tenant.id,
                MonitoringSubscription.id == subscription.id,
            )
        )
        current.monitor_claim_token = uuid4()
        current.monitor_lease_expires_at = datetime.now(UTC) - timedelta(seconds=1)
    provider.observations["UA218"] = flight("B12", now + timedelta(seconds=299))
    concurrent = await asyncio.gather(
        MonitorWorker(factory, registry, on_change=notifier.notify).poll_once(
            tenant.id, at=now + timedelta(seconds=6)
        ),
        MonitorWorker(factory, registry, on_change=notifier.notify).poll_once(
            tenant.id, at=now + timedelta(seconds=6)
        ),
    )
    changes = [change for batch in concurrent for change in batch]
    assert len(changes) == 1 and changes[0].changed is True

    console = ConsoleChannelAdapter()
    assert await drain_once(factory, ChannelRegistry({"whatsapp": console}), tenant.id) == {
        "accepted": 1,
        "failed": 2,
    }
    assert len(console.messages) == 1

    async with factory() as session:
        observations = list(
            await session.scalars(
                select(MonitoringObservation)
                .where(MonitoringObservation.tenant_id == tenant.id)
                .order_by(MonitoringObservation.observed_at)
            )
        )
        deliveries = list(
            await session.scalars(
                select(OutboundDelivery).where(OutboundDelivery.tenant_id == tenant.id)
            )
        )
        current = await session.scalar(
            select(type(subscription)).where(
                type(subscription).tenant_id == tenant.id,
                type(subscription).id == subscription.id,
            )
        )
    assert [row.fingerprint is not None for row in observations] == [True, True, True, False, True]
    assert len(deliveries) == 3
    assert current.last_state_payload["departure_gate"] == "B12"
    assert current.monitor_claim_token is None
    assert current.monitor_lease_expires_at is None


@pytest.mark.asyncio
async def test_monitor_lease_fences_provider_result_after_expiry(engine: AsyncEngine) -> None:
    from vayca_agent.providers.registry import ProviderRegistry
    from vayca_agent.workers.monitor import MonitorWorker

    class PausedFlightProvider:
        def __init__(self, value: FlightObservation) -> None:
            self.value = value
            self.calls = 0
            self.started = asyncio.Event()
            self.release = asyncio.Event()

        async def observe(self, flight_number, *, departure_date=None):
            del flight_number, departure_date
            self.calls += 1
            if self.calls == 1:
                self.started.set()
                await self.release.wait()
            return self.value

    factory = create_session_factory(engine)
    now = datetime(2026, 9, 2, 12, 0, tzinfo=UTC)
    async with factory() as session:
        repo = Repository(session)
        tenant = await repo.create_tenant("monitor-lease-fence", "Monitor lease fence")
        subscription = await repo.create_monitoring_subscription(
            tenant.id,
            provider="paused",
            subject="UA218#2026-09-02",
            interval_seconds=1,
            next_check_at=now,
        )
        await session.commit()

    provider = PausedFlightProvider(
        FlightObservation(
            flight_number="UA218",
            observed_at=now,
            status="scheduled",
            departure_at=datetime(2026, 9, 2, 18, 0, tzinfo=UTC),
            departure_gate="A4",
            source="synthetic-flight",
        )
    )
    registry = ProviderRegistry()
    registry.register("flight", "paused", provider)
    worker = MonitorWorker(factory, registry)
    pending = asyncio.create_task(worker.poll_once(tenant.id, at=now))
    await provider.started.wait()

    async with factory() as session, session.begin():
        current = await session.scalar(
            select(MonitoringSubscription).where(
                MonitoringSubscription.tenant_id == tenant.id,
                MonitoringSubscription.id == subscription.id,
            )
        )
        current.monitor_lease_expires_at = datetime.now(UTC) - timedelta(seconds=1)
    provider.release.set()

    assert await pending == []
    recovered = await worker.poll_once(tenant.id, at=now)
    assert len(recovered) == 1 and recovered[0].changed is False
    assert provider.calls == 2

    async with factory() as session:
        observations = list(
            await session.scalars(
                select(MonitoringObservation).where(
                    MonitoringObservation.tenant_id == tenant.id,
                )
            )
        )
        current = await session.scalar(
            select(MonitoringSubscription).where(
                MonitoringSubscription.tenant_id == tenant.id,
                MonitoringSubscription.id == subscription.id,
            )
        )
    assert len(observations) == 1
    assert current.last_state_payload["departure_gate"] == "A4"
    assert current.monitor_claim_token is None
    assert current.monitor_lease_expires_at is None


@pytest.mark.asyncio
async def test_monitor_callback_expiry_rolls_back_claimed_transition(engine: AsyncEngine) -> None:
    from vayca_agent.providers.fake import FakeFlightProvider
    from vayca_agent.providers.registry import ProviderRegistry
    from vayca_agent.workers.monitor import MonitorWorker

    factory = create_session_factory(engine)
    now = datetime(2026, 9, 2, 12, 0, tzinfo=UTC)
    async with factory() as session:
        repo = Repository(session)
        tenant = await repo.create_tenant("monitor-callback-fence", "Monitor callback fence")
        subscription = await repo.create_monitoring_subscription(
            tenant.id,
            provider="fake",
            subject="UA218#2026-09-02",
            interval_seconds=1,
            next_check_at=now,
        )
        await session.commit()

    def flight(gate: str, observed_at: datetime) -> FlightObservation:
        return FlightObservation(
            flight_number="UA218",
            observed_at=observed_at,
            status="scheduled",
            departure_at=datetime(2026, 9, 2, 18, 0, tzinfo=UTC),
            departure_gate=gate,
            source="synthetic-flight",
        )

    provider = FakeFlightProvider({"UA218": flight("A4", now)})
    registry = ProviderRegistry()
    registry.register("flight", "fake", provider)
    worker = MonitorWorker(factory, registry, monitor_lease_seconds=1)
    assert (await worker.poll_once(tenant.id, at=now))[0].changed is False
    provider.observations["UA218"] = flight("B12", now + timedelta(minutes=1))

    async def slow_callback(change, repo):
        del change, repo
        await asyncio.sleep(1.25)

    stale_worker = MonitorWorker(
        factory,
        registry,
        on_change=slow_callback,
        monitor_lease_seconds=1,
    )
    assert await stale_worker.poll_once(tenant.id, at=now + timedelta(seconds=1)) == []

    async with factory() as session:
        observations = list(
            await session.scalars(
                select(MonitoringObservation).where(
                    MonitoringObservation.tenant_id == tenant.id,
                )
            )
        )
        current = await session.scalar(
            select(MonitoringSubscription).where(
                MonitoringSubscription.tenant_id == tenant.id,
                MonitoringSubscription.id == subscription.id,
            )
        )
    assert len(observations) == 1
    assert current.last_state_payload["departure_gate"] == "A4"
    assert current.monitor_claim_token is not None
    assert current.monitor_lease_expires_at <= datetime.now(UTC)

    recovered = await worker.poll_once(tenant.id, at=now + timedelta(seconds=1))
    assert len(recovered) == 1 and recovered[0].changed is True
    async with factory() as session:
        observations = list(
            await session.scalars(
                select(MonitoringObservation).where(
                    MonitoringObservation.tenant_id == tenant.id,
                )
            )
        )
        current = await session.scalar(
            select(MonitoringSubscription).where(
                MonitoringSubscription.tenant_id == tenant.id,
                MonitoringSubscription.id == subscription.id,
            )
        )
    assert len(observations) == 2
    assert current.last_state_payload["departure_gate"] == "B12"
    assert current.monitor_claim_token is None
    assert current.monitor_lease_expires_at is None


@pytest.mark.asyncio
async def test_synthetic_flight_monitor_matrix_is_tenant_scoped(engine: AsyncEngine) -> None:
    from vayca_agent.providers.fake import FakeFlightProvider
    from vayca_agent.providers.registry import ProviderRegistry
    from vayca_agent.services.outbox import drain_once
    from vayca_agent.workers.monitor import MonitorWorker

    factory = create_session_factory(engine)
    now = datetime.now(UTC)

    async with factory() as session:
        repo = Repository(session)
        tenant_a = await repo.create_tenant("flight-matrix-a", "Flight matrix A")
        user_a = await repo.create_user(tenant_a.id, display_name="Opted-in traveler")
        identity_a = await repo.create_channel_identity(
            tenant_a.id,
            provider="whatsapp",
            channel=Channel.WHATSAPP,
            external_identity="+15555550124",
            user_id=user_a.id,
        )
        conversation_a = await repo.create_conversation(
            tenant_a.id,
            owner_user_id=user_a.id,
            channel_identity_id=identity_a.id,
            provider="whatsapp",
            channel=Channel.WHATSAPP,
            external_thread_id="flight-matrix-a",
            metadata={"reminder_delivery_enabled": True},
        )
        await repo.append_message(
            tenant_a.id,
            conversation_id=conversation_a.id,
            text="Monitor my flight",
            sender=identity_a.external_identity,
            sender_user_id=user_a.id,
            provider="whatsapp",
            channel=Channel.WHATSAPP,
            occurred_at=now,
        )
        subscription_a = await repo.create_monitoring_subscription(
            tenant_a.id,
            provider="fake",
            subject="UA218#2026-09-02",
            user_id=user_a.id,
            interval_seconds=1,
            next_check_at=now,
        )

        tenant_b = await repo.create_tenant("flight-matrix-b", "Flight matrix B")
        user_b = await repo.create_user(tenant_b.id, display_name="Opted-out traveler")
        identity_b = await repo.create_channel_identity(
            tenant_b.id,
            provider="whatsapp",
            channel=Channel.WHATSAPP,
            external_identity="+15555550125",
            user_id=user_b.id,
        )
        await repo.create_conversation(
            tenant_b.id,
            owner_user_id=user_b.id,
            channel_identity_id=identity_b.id,
            provider="whatsapp",
            channel=Channel.WHATSAPP,
            external_thread_id="flight-matrix-b",
            metadata={"reminder_delivery_enabled": False},
        )
        subscription_b = await repo.create_monitoring_subscription(
            tenant_b.id,
            provider="fake",
            subject="UA218#2026-09-02",
            user_id=user_b.id,
            interval_seconds=1,
            next_check_at=now,
        )
        await session.commit()

    def flight(
        status: str,
        observed_at: datetime,
        *,
        delay_minutes: int | None = None,
        cancelled: bool = False,
        diverted: bool = False,
    ) -> FlightObservation:
        return FlightObservation(
            flight_number="UA218",
            observed_at=observed_at,
            status=status,
            departure_at=datetime(2026, 9, 2, 18, 0, tzinfo=UTC),
            delay_minutes=delay_minutes,
            cancelled=cancelled,
            diverted=diverted,
            source="synthetic-flight",
        )

    provider = FakeFlightProvider({"UA218": flight("scheduled", now)})
    registry = ProviderRegistry()
    registry.register("flight", "fake", provider)
    notifier = FlightAlertNotifier(factory)
    worker = MonitorWorker(factory, registry, on_change=notifier.notify)

    changes_a = await worker.poll_once(tenant_a.id, at=now)
    changes_b = await worker.poll_once(tenant_b.id, at=now)

    provider.observations["UA218"] = flight("delayed", now + timedelta(minutes=1), delay_minutes=30)
    changes_a += await worker.poll_once(tenant_a.id, at=now + timedelta(seconds=1))
    changes_b += await worker.poll_once(tenant_b.id, at=now + timedelta(seconds=1))

    provider.observations["UA218"] = flight("delayed", now + timedelta(minutes=2), delay_minutes=30)
    changes_a += await worker.poll_once(tenant_a.id, at=now + timedelta(seconds=2))
    changes_b += await worker.poll_once(tenant_b.id, at=now + timedelta(seconds=2))

    provider.observations["UA218"] = flight("cancelled", now + timedelta(minutes=3), cancelled=True)
    changes_a += await worker.poll_once(tenant_a.id, at=now + timedelta(seconds=3))
    changes_b += await worker.poll_once(tenant_b.id, at=now + timedelta(seconds=3))

    provider.observations["UA218"] = flight("cancelled", now + timedelta(minutes=4), cancelled=True)
    changes_a += await worker.poll_once(tenant_a.id, at=now + timedelta(seconds=4))
    changes_b += await worker.poll_once(tenant_b.id, at=now + timedelta(seconds=4))

    provider.observations["UA218"] = flight("diverted", now + timedelta(minutes=5), diverted=True)
    changes_a += await worker.poll_once(tenant_a.id, at=now + timedelta(seconds=5))
    changes_b += await worker.poll_once(tenant_b.id, at=now + timedelta(seconds=5))

    console_a = ConsoleChannelAdapter()
    console_b = ConsoleChannelAdapter()
    assert await drain_once(factory, ChannelRegistry({"whatsapp": console_a}), tenant_a.id) == {
        "accepted": 1,
        "failed": 2,
    }
    assert await drain_once(factory, ChannelRegistry({"whatsapp": console_b}), tenant_b.id) == {}

    async with factory() as session:
        observations_a = list(
            await session.scalars(
                select(MonitoringObservation)
                .where(MonitoringObservation.tenant_id == tenant_a.id)
                .order_by(MonitoringObservation.observed_at)
            )
        )
        observations_b = list(
            await session.scalars(
                select(MonitoringObservation)
                .where(MonitoringObservation.tenant_id == tenant_b.id)
                .order_by(MonitoringObservation.observed_at)
            )
        )
        deliveries = list(await session.scalars(select(OutboundDelivery)))
        current_a = await session.scalar(
            select(MonitoringSubscription).where(
                MonitoringSubscription.tenant_id == tenant_a.id,
                MonitoringSubscription.id == subscription_a.id,
            )
        )
        current_b = await session.scalar(
            select(MonitoringSubscription).where(
                MonitoringSubscription.tenant_id == tenant_b.id,
                MonitoringSubscription.id == subscription_b.id,
            )
        )

    assert [change.changed for change in changes_a] == [False, True, False, True, False, True]
    assert [change.changed for change in changes_b] == [False, True, False, True, False, True]
    assert len(observations_a) == 4 and len(observations_b) == 4
    assert len(deliveries) == 3
    assert {delivery.tenant_id for delivery in deliveries} == {tenant_a.id}
    assert len(console_a.messages) == 1 and console_b.messages == []
    assert "diverted" in console_a.messages[0].text
    assert current_a.last_state_payload["status"] == "diverted"
    assert current_b.last_state_payload["status"] == "diverted"


@pytest.mark.asyncio
@pytest.mark.parametrize("push", [False, True])
async def test_monitor_rejects_stale_evidence_and_recovers(engine, push):
    from vayca_agent.providers.fake import FakeFlightProvider
    from vayca_agent.providers.registry import ProviderRegistry
    from vayca_agent.workers.monitor import MonitorWorker

    now = datetime(2026, 9, 2, 12, tzinfo=UTC)
    factory = create_session_factory(engine)
    async with factory() as session:
        repo = Repository(session)
        tenant = await repo.create_tenant("freshness", "Freshness")
        subscription = await repo.create_monitoring_subscription(
            tenant.id, provider="fake", subject="UA218", interval_seconds=1
        )
        await session.commit()
    baseline = FlightObservation(
        flight_number="UA218",
        observed_at=now,
        status="scheduled",
        departure_gate="A4",
        source="fake",
    )
    provider = FakeFlightProvider()
    registry = ProviderRegistry()
    registry.register("flight", "fake", provider)
    callbacks = []

    async def on_change(change, repo):
        callbacks.append(change)

    worker = MonitorWorker(factory, registry, on_change=on_change)

    async def observe(value, at):
        if push:
            return await worker.handle_provider_event(tenant.id, subscription.id, value, at=at)
        provider.observations["UA218"] = value
        return (await worker.poll_once(tenant.id, at=at))[0]

    assert not (await observe(baseline, now)).changed
    for index, (updates, expected) in enumerate(
        [
            ({"observed_at": now - timedelta(minutes=1)}, "provider_out_of_order"),
            ({"last_updated": now - timedelta(minutes=16), "fetched_at": now}, "provider_stale"),
            ({"observed_at": now + timedelta(minutes=6)}, "provider_future_timestamp"),
        ],
        start=1,
    ):
        rejected = await observe(
            baseline.model_copy(update={"departure_gate": "OLD", **updates}),
            now + timedelta(seconds=index),
        )
        assert rejected.status == expected
        assert not rejected.changed and rejected.observation is None
    assert callbacks == []
    async with factory() as session:
        current = await session.get(MonitoringSubscription, subscription.id)
        assert current.last_state_payload["departure_gate"] == "A4"
        assert current.last_state_sequence == 1
        rows = list(await session.scalars(select(MonitoringObservation)))
        assert len(rows) == 4
        assert sum(row.fingerprint is not None for row in rows) == 1
    fresh = baseline.model_copy(
        update={
            "observed_at": now + timedelta(seconds=4),
            "departure_gate": "B12",
        }
    )
    assert (await observe(fresh, now + timedelta(seconds=4))).changed
    assert not (await observe(fresh, now + timedelta(seconds=5))).changed
    assert len(callbacks) == 1


@pytest.mark.asyncio
async def test_reply_to_outbound_message_reuses_its_conversation(engine):  # noqa: F811
    factory = create_session_factory(engine)
    async with factory() as session:
        repo = Repository(session)
        tenant = await repo.create_tenant("reply-context", "Reply context")
        user = await repo.create_user(tenant.id, display_name="Owner")
        await session.commit()

    coordinator = ApplicationCoordinator(factory)
    first = IncomingEnvelope(
        tenant_id=tenant.id,
        user_id=user.id,
        channel=Channel.WHATSAPP,
        provider="whatsapp",
        external_message_id="first-inbound",
        external_thread_id="first-chat",
        sender="15550000001",
        text="Plan my trip",
        timestamp=datetime.now(UTC),
    )
    first_row, _ = await coordinator.persist_message(first, thread_id="first-chat")
    async with factory() as session:
        session.add(
            OutboundDelivery(
                id=uuid4(),
                tenant_id=tenant.id,
                user_id=user.id,
                provider="whatsapp",
                dedupe_key="reply-context-outbound",
                message={"thread_id": "first-chat", "text": "Where are you going?"},
                status="accepted",
                attempts=1,
                available_at=datetime.now(UTC),
                expires_at=datetime.now(UTC) + timedelta(hours=1),
                external_message_id="outbound-question",
            )
        )
        await session.commit()
    followup = first.model_copy(
        update={
            "external_message_id": "followup-inbound",
            "envelope_id": uuid4(),
            "external_thread_id": "new-chat",
            "metadata": {"reply_to_id": "outbound-question"},
            "text": "Paris",
        }
    )
    followup_row, _ = await coordinator.persist_message(followup, thread_id="new-chat")
    assert followup_row.conversation_id == first_row.conversation_id
