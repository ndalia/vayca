"""Private events survive intake crashes without granting channel authority."""

import asyncio
from datetime import UTC, date, datetime
from uuid import UUID

import httpx
import pytest
from langgraph.checkpoint.memory import MemorySaver
from sqlalchemy import func, select
from tests.integration.test_channel_linking import setup
from tests.integration.test_inbox import expire, runtime_for
from tests.integration.test_postgres_persistence import engine, pytestmark  # noqa: F401
from tests.integration.test_private_intake import application, headers

from vayca_agent.db.models import ExternalEvent, InboundWork, Message, OutboundDelivery
from vayca_agent.db.session import UnitOfWork
from vayca_agent.domain.enums import DependencyType, EventProcessingStatus, TripItemKind
from vayca_agent.graph import build_graph
from vayca_agent.services.coordinator import ApplicationCoordinator
from vayca_agent.services.inbox import process
from vayca_agent.services.private_intake import EVENT_PROVIDER, PROVIDER
from vayca_agent.services.runtime import Runtime


def with_graph(factory, sent):
    runtime = runtime_for(factory, sent)
    runtime.graph = build_graph(MemorySaver(), runtime.coordinator.graph_dependencies())
    return runtime


@pytest.mark.asyncio
@pytest.mark.parametrize("crash", ["event_saved", "reply_saved", "error_reply_saved", "acting"])
async def test_event_crash_recovery_has_one_private_outcome(engine, monkeypatch, crash):  # noqa: F811
    factory, tenant, other, owner, peer = await setup(engine)
    sent = []
    runtime = with_graph(factory, sent)
    if crash == "error_reply_saved":

        async def fail_context(request):
            raise RuntimeError("PRIVATE_EXCEPTION_SENTINEL")

        dependencies = runtime.coordinator.graph_dependencies()
        dependencies.load_context = fail_context
        runtime.graph = build_graph(MemorySaver(), dependencies)
    body = {
        "event_type": "flight.arrival.updated",
        "source_provider": "test-observation",
        "external_event_id": "same-source-id",
        "thread_id": "untrusted-thread",
        "payload": {
            "flight_number": "UA218",
            "recipient": "15559999999",
            "sender": "15559999999",
            "channel": "whatsapp",
            "channel_adapter": "whatsapp",
            "request_id": "untrusted-request",
            "thread_id": "untrusted-checkpoint",
            "user_id": str(peer),
        },
    }
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=application(runtime)), base_url="http://test"
    ) as client:
        assert (await client.post("/v1/events", json=body)).status_code == 401
        accepted, duplicate = await asyncio.gather(
            *[
                client.post("/v1/events", headers=headers(tenant, owner), json=body)
                for _ in range(2)
            ]
        )
        assert accepted.status_code == duplicate.status_code == 202
        job = accepted.json()
        assert duplicate.json()["work_id"] == job["work_id"]
        assert accepted.headers["cache-control"] == "no-store"
        assert accepted.headers["location"] == job["status_url"]
        for tid, uid in ((tenant, peer), (other, owner)):
            assert (
                await client.get(job["status_url"], headers=headers(tid, uid))
            ).status_code == 404
        work_id = UUID(job["work_id"])
        async with factory() as session:
            work = await session.get(InboundWork, work_id)
            assert work.provider == EVENT_PROVIDER and work.envelope["provider"] == PROVIDER
            assert "untrusted" not in str(work.envelope)
            assert "15559999999" not in str(work.envelope)
            assert await session.scalar(select(func.count()).select_from(ExternalEvent)) == 0
            assert await session.scalar(select(func.count()).select_from(Message)) == 0
        method = {
            "event_saved": "persist_event",
            "reply_saved": "_send_response",
            "error_reply_saved": "_send_response",
            "acting": "_process_inbox_event",
        }[crash]
        cls = Runtime if crash == "acting" else ApplicationCoordinator
        original = getattr(cls, method)
        reached = asyncio.Event()

        async def cancel(self, *args, **kwargs):
            if crash != "acting":
                await original(self, *args, **kwargs)
            reached.set()
            await asyncio.Event().wait()

        with monkeypatch.context() as patch:
            patch.setattr(cls, method, cancel)
            worker = asyncio.create_task(process(runtime, tenant, work_id))
            await asyncio.wait_for(reached.wait(), timeout=5)
            worker.cancel()
            with pytest.raises(asyncio.CancelledError):
                await worker
        async with factory() as session:
            work = await session.get(InboundWork, work_id)
            assert work.result["event_id"]
            assert await session.scalar(select(func.count()).select_from(ExternalEvent)) == 1
        await expire(factory, work_id)
        restarted = with_graph(factory, sent)
        expected = "review" if crash == "acting" else "completed"
        assert await process(restarted, tenant, work_id) == expected
        result = (await client.get(job["status_url"], headers=headers(tenant, owner))).json()
        assert result["status"] == ("failed" if crash == "error_reply_saved" else expected)
        assert "PRIVATE_EXCEPTION_SENTINEL" not in str(result)
        assert result["response"]["status"] == "available"
        if crash == "acting":
            assert "check your itinerary" in result["response"]["text"]
        elif crash == "error_reply_saved":
            assert result["error_code"] == "load_context_failed"
        else:
            assert "haven't matched" in result["response"]["text"]
        # The saved command is immutable even when a retry supplies a different observation.
        retry = await client.post(
            "/v1/events",
            headers=headers(tenant, owner),
            json={**body, "payload": {"flight_number": "CHANGED"}},
        )
        assert retry.status_code == 200 and retry.json()["work_id"] == job["work_id"]
        assert await process(restarted, tenant, work_id) == expected
        async with factory() as session:
            event = await session.scalar(select(ExternalEvent))
            assert event.payload == {"flight_number": "UA218"}
            assert event.processing_status == (
                EventProcessingStatus.FAILED
                if crash in {"acting", "error_reply_saved"}
                else EventProcessingStatus.PROCESSED
            )
            assert event.processed_at is not None
            assert await session.scalar(select(func.count()).select_from(OutboundDelivery)) == 1
            delivery = await session.scalar(select(OutboundDelivery))
            assert delivery.provider == PROVIDER and delivery.attempts == 0
            assert delivery.message["recipient"] == str(owner)
        # Provider IDs are namespaced per authenticated owner, not globally reused.
        peer_job = await client.post("/v1/events", headers=headers(tenant, peer), json=body)
        assert peer_job.status_code == 202 and peer_job.json()["work_id"] != job["work_id"]
    assert sent == []


@pytest.mark.asyncio
async def test_event_trip_authority_is_checked_before_acceptance_and_again_in_worker(engine):  # noqa: F811
    factory, tenant, _, owner, peer = await setup(engine)
    runtime = with_graph(factory, [])
    async with UnitOfWork(factory) as uow:
        trip = await uow.repo.create_trip(
            tenant,
            owner_user_id=owner,
            name="Trip",
            starts_on=date(2026, 9, 12),
            ends_on=date(2026, 9, 13),
        )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=application(runtime)), base_url="http://test"
    ) as client:
        for body in (
            {"trip_id": str(trip.id)},
            {"payload": {"trip_id": str(trip.id)}},
        ):
            assert (
                await client.post(
                    "/v1/events",
                    headers=headers(tenant, peer),
                    json={"event_type": "flight.update", **body},
                )
            ).status_code == 404
        job = (
            await client.post(
                "/v1/events",
                headers=headers(tenant, owner),
                json={"event_type": "flight.update", "payload": {"trip_id": str(trip.id)}},
            )
        ).json()
        async with UnitOfWork(factory) as uow:
            current = await uow.repo.get_trip(tenant, trip.id)
            current.owner_user_id = peer
        for attempt in range(3):
            outcome = await process(runtime, tenant, UUID(job["work_id"]))
            assert outcome == ("failed" if attempt == 2 else "pending")
            await expire(factory, UUID(job["work_id"]))
        response = (await client.get(job["status_url"], headers=headers(tenant, owner))).json()
        assert response["status"] == "failed" and response["response"]["text"]
    async with factory() as session:
        assert await session.scalar(select(func.count()).select_from(ExternalEvent)) == 0


@pytest.mark.asyncio
async def test_delay_event_produces_owned_approval_preview_and_rejection_reply(engine):  # noqa: F811
    factory, tenant, _, owner, peer = await setup(engine)
    sent = []
    runtime = with_graph(factory, sent)
    async with UnitOfWork(factory) as uow:
        trip = await uow.repo.create_trip(
            tenant,
            owner_user_id=owner,
            name="Seattle",
            starts_on=date(2026, 9, 12),
            ends_on=date(2026, 9, 13),
        )
        flight = await uow.repo.create_trip_item(
            tenant,
            trip_id=trip.id,
            kind=TripItemKind.FLIGHT,
            title="UA218",
            starts_at=datetime(2026, 9, 12, 12, tzinfo=UTC),
            ends_at=datetime(2026, 9, 12, 14, tzinfo=UTC),
        )
        dinner = await uow.repo.create_trip_item(
            tenant,
            trip_id=trip.id,
            kind=TripItemKind.DINING,
            title="Dinner with friends",
            starts_at=datetime(2026, 9, 12, 15, tzinfo=UTC),
            ends_at=datetime(2026, 9, 12, 16, tzinfo=UTC),
        )
        await uow.repo.create_trip_dependency(
            tenant,
            trip_id=trip.id,
            source_item_id=flight.id,
            target_item_id=dinner.id,
            relationship=DependencyType.AFTER,
            buffer_minutes=30,
        )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=application(runtime)), base_url="http://test"
    ) as client:
        job = (
            await client.post(
                "/v1/events",
                headers=headers(tenant, owner),
                json={
                    "event_type": "flight.delay",
                    "trip_id": str(trip.id),
                    "payload": {"changed_item_id": str(flight.id), "delay_minutes": 180},
                },
            )
        ).json()
        assert await process(runtime, tenant, UUID(job["work_id"])) == "completed"
        pending = (await client.get(job["status_url"], headers=headers(tenant, owner))).json()
        assert pending["status"] == "awaiting_approval"
        assert len(pending["approvals"]) == 1
        assert pending["approvals"][0]["title"] == "Move Dinner with friends"
        assert pending["approvals"][0]["description"]
        approval_url = f"/v1/approvals/{pending['approval_ids'][0]}/respond"
        assert (
            await client.post(
                approval_url,
                headers=headers(tenant, peer),
                json={"approved": False},
            )
        ).status_code == 404
        async with factory() as session:
            event = await session.scalar(select(ExternalEvent))
            assert event.processing_status == EventProcessingStatus.PROCESSING
            assert event.processed_at is None
        resolved = await client.post(
            approval_url,
            headers=headers(tenant, owner),
            json={"approved": False},
        )
        assert resolved.status_code == 202
        assert await process(runtime, tenant, UUID(resolved.json()["work_id"])) == "completed"
        done = (await client.get(job["status_url"], headers=headers(tenant, owner))).json()
        assert done["status"] == "completed" and done["approvals"] == []
        assert "No changes were made" in done["response"]["text"]
    async with factory() as session:
        event = await session.scalar(select(ExternalEvent))
        assert event.processing_status == EventProcessingStatus.PROCESSED
        assert event.processed_at is not None
    assert sent == []
