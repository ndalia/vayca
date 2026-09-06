"""Real PostgreSQL checkpoints and canonical approval/execution crash recovery."""

import asyncio
from datetime import UTC, date, datetime
from uuid import UUID

import httpx
import pytest
from sqlalchemy import func, select
from tests.integration.test_channel_linking import setup
from tests.integration.test_inbox import expire, runtime_for
from tests.integration.test_postgres_persistence import (  # noqa: F401
    TEST_DATABASE_URL,
    engine,
    pytestmark,
)
from tests.integration.test_private_intake import application, headers

from vayca_agent.db.checkpoints import checkpoint_saver
from vayca_agent.db.models import Approval, AuditLog, ExecutionRecord, InboundWork, OutboundDelivery
from vayca_agent.db.session import UnitOfWork
from vayca_agent.domain.enums import ApprovalStatus, DependencyType, TripItemKind
from vayca_agent.graph import build_graph
from vayca_agent.providers.executor import SimulatedActionExecutor
from vayca_agent.services.coordinator import ApplicationCoordinator
from vayca_agent.services.inbox import process
from vayca_agent.services.private_intake import APPROVAL_PROVIDER


async def seed(factory, tenant, owner):
    async with UnitOfWork(factory) as uow:
        trip = await uow.repo.create_trip(
            tenant,
            owner_user_id=owner,
            name="Test trip",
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
        for hour in (15, 16):
            dinner = await uow.repo.create_trip_item(
                tenant,
                trip_id=trip.id,
                kind=TripItemKind.DINING,
                title=f"Plan {hour}",
                starts_at=datetime(2026, 9, 12, hour, tzinfo=UTC),
            )
            await uow.repo.create_trip_dependency(
                tenant,
                trip_id=trip.id,
                source_item_id=flight.id,
                target_item_id=dinner.id,
                relationship=DependencyType.AFTER,
                buffer_minutes=30,
            )
    return trip, flight


def runtime_with_saver(factory, sent, saver):
    runtime = runtime_for(factory, sent)
    runtime.graph = build_graph(saver, runtime.coordinator.graph_dependencies())
    return runtime


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "crash", ["accepted", "decision_saved", "execution_saved", "provider_unknown", "reply_saved"]
)
async def test_approval_restart_uses_durable_decision_and_checkpoint(engine, monkeypatch, crash):  # noqa: F811
    factory, tenant, other, owner, peer = await setup(engine)
    trip, flight = await seed(factory, tenant, owner)
    sent, provider_calls = [], []
    executor = SimulatedActionExecutor.execute

    async def counted(self, action, **kwargs):
        provider_calls.append(action.id)
        return await executor(self, action, **kwargs)

    monkeypatch.setattr(SimulatedActionExecutor, "execute", counted)
    async with checkpoint_saver(TEST_DATABASE_URL) as saver:
        await saver.setup()
        runtime = runtime_with_saver(factory, sent, saver)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=application(runtime)), base_url="http://test"
        ) as client:
            event_job = (
                await client.post(
                    "/v1/events",
                    headers=headers(tenant, owner),
                    json={
                        "event_type": "flight.delay",
                        "trip_id": str(trip.id),
                        "payload": {"changed_item_id": str(flight.id), "delay_minutes": 240},
                    },
                )
            ).json()
            assert await process(runtime, tenant, UUID(event_job["work_id"])) == "completed"
            preview = (
                await client.get(event_job["status_url"], headers=headers(tenant, owner))
            ).json()
            assert len(preview["approvals"]) == 2
            approval_ids = preview["approval_ids"]
            url = f"/v1/approvals/{approval_ids[0]}/respond"
            for tid, uid in ((tenant, peer), (other, owner)):
                assert (
                    await client.post(url, headers=headers(tid, uid), json={"approved": True})
                ).status_code == 404
            accepted, duplicate = await asyncio.gather(
                *[
                    client.post(url, headers=headers(tenant, owner), json={"approved": True})
                    for _ in range(2)
                ]
            )
            assert accepted.status_code == duplicate.status_code == 202
            job = accepted.json()
            assert duplicate.json()["work_id"] == job["work_id"]
            # Every action in one graph preview shares the same immutable answer.
            sibling_url = f"/v1/approvals/{approval_ids[1]}/respond"
            conflict = await client.post(
                sibling_url, headers=headers(tenant, owner), json={"approved": False}
            )
            assert conflict.status_code == 409
            sibling = await client.post(
                sibling_url, headers=headers(tenant, owner), json={"approved": True}
            )
            assert sibling.json()["work_id"] == job["work_id"]
            work_id = UUID(job["work_id"])
            async with factory() as session:
                work = await session.get(InboundWork, work_id)
                assert work.provider == APPROVAL_PROVIDER
                assert await session.scalar(select(func.count()).select_from(ExecutionRecord)) == 0
                assert (
                    await session.get(Approval, UUID(approval_ids[0]))
                ).status == ApprovalStatus.PENDING
            thread_id = work.thread_id
            if crash != "accepted":
                cls, method = {
                    "decision_saved": (ApplicationCoordinator, "record_approval_response"),
                    "execution_saved": (ApplicationCoordinator, "execute"),
                    "provider_unknown": (SimulatedActionExecutor, "execute"),
                    "reply_saved": (ApplicationCoordinator, "_send_response"),
                }[crash]
                original = getattr(cls, method)
                reached = asyncio.Event()

                async def pause(self, *args, **kwargs):
                    await original(self, *args, **kwargs)
                    reached.set()
                    await asyncio.Event().wait()

                with monkeypatch.context() as patch:
                    patch.setattr(cls, method, pause)
                    runtime.graph = build_graph(saver, runtime.coordinator.graph_dependencies())
                    worker = asyncio.create_task(process(runtime, tenant, work_id))
                    await asyncio.wait_for(reached.wait(), timeout=10)
                    worker.cancel()
                    with pytest.raises(asyncio.CancelledError):
                        await worker
                await expire(factory, work_id)
    # A new saver connection and a new graph prove recovery does not use process memory.
    async with checkpoint_saver(TEST_DATABASE_URL) as saver:
        restarted = runtime_with_saver(factory, sent, saver)
        assert await process(restarted, tenant, work_id) == "completed"
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=application(restarted)), base_url="http://test"
        ) as client:
            result = (await client.get(job["status_url"], headers=headers(tenant, owner))).json()
            original = (
                await client.get(event_job["status_url"], headers=headers(tenant, owner))
            ).json()
            assert original["response"] == result["response"]
            assert result["response"]["status"] == "available"
            assert result["status"] == ("review" if crash == "provider_unknown" else "completed")
            if crash == "provider_unknown":
                assert result["error_code"] == "execution_requires_review"
                assert "check your itinerary" in result["response"]["text"]
                assert len(provider_calls) == 1
            else:
                assert len(provider_calls) == 2 and len(set(provider_calls)) == 2
            retry = await client.post(url, headers=headers(tenant, owner), json={"approved": True})
            assert retry.status_code == 200 and retry.json()["work_id"] == job["work_id"]
            assert (
                await client.post(url, headers=headers(tenant, owner), json={"approved": False})
            ).status_code == 409
            assert await process(restarted, tenant, work_id) == "completed"
        async with factory() as session:
            assert (
                await session.scalar(
                    select(func.count())
                    .select_from(AuditLog)
                    .where(AuditLog.event_type == "approval_responded")
                )
                == 2
            )
            assert await session.scalar(select(func.count()).select_from(OutboundDelivery)) == 2
        await saver.adelete_thread(thread_id)
    assert sent == []
