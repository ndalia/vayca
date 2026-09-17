"""Private HTTP intake, durable retrieval and no external delivery authority."""

import asyncio
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from uuid import UUID, uuid4

import httpx
import pytest
from sqlalchemy import func, select
from tests.integration.test_channel_linking import envelope, setup
from tests.integration.test_inbox import expire, runtime_for
from tests.integration.test_photo_inbox import ready
from tests.integration.test_postgres_persistence import engine, pytestmark  # noqa: F401

from vayca_agent.api.dependencies import AppContainer
from vayca_agent.config import Settings
from vayca_agent.db.models import (
    Approval,
    Conversation,
    InboundWork,
    Message,
    OutboundDelivery,
    TripItem,
)
from vayca_agent.db.session import UnitOfWork
from vayca_agent.domain.enums import ActionType, ApprovalStatus, Channel
from vayca_agent.domain.messages import MessageAttachment, OutboundMessage
from vayca_agent.main import create_app
from vayca_agent.providers.storage import LocalFilesystemStorage
from vayca_agent.services import outbox
from vayca_agent.services.attachment_service import AttachmentService
from vayca_agent.services.coordinator import ApplicationCoordinator
from vayca_agent.services.inbox import drain_once, process
from vayca_agent.services.plan_conversation import proposal_text
from vayca_agent.services.plans import PlanInput
from vayca_agent.services.private_intake import PROVIDER
from vayca_agent.services.reservation_extractor import ReservationExtraction
from vayca_agent.services.runtime import Runtime


def application(runtime):
    settings = Settings(_env_file=None, app_env="test", internal_api_key="private")
    return create_app(
        settings=settings, container=AppContainer(settings=settings, coordinator=runtime)
    )


def headers(tenant, owner):
    return {"X-Internal-API-Key": "private", "X-Tenant-ID": str(tenant), "X-User-ID": str(owner)}


@pytest.mark.asyncio
async def test_private_http_receipt_retrieval_is_scoped_and_never_sends(engine, monkeypatch):  # noqa: F811
    factory, tenant, other, owner, peer = await setup(engine)
    sent = []
    runtime = runtime_for(factory, sent)
    app = application(runtime)
    body = {
        "external_message_id": "request-one",
        "text": "Hi Vayca",
        "channel": "whatsapp",
        "provider": "whatsapp",
        "sender": "15559999999",
        "recipients": ["15558888888"],
        "metadata": {
            "channel_adapter": "whatsapp",
            "recipient": "15558888888",
            "proposed_action_ids": ["PRIVATE_SENTINEL"],
        },
        "payload": {"channel_adapter": "whatsapp", "recipient": "15558888888"},
        "user_id": str(peer),
    }
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        assert (await client.post("/v1/messages", json=body)).status_code == 401
        accepted = await client.post("/v1/messages", headers=headers(tenant, owner), json=body)
        assert accepted.status_code == 202 and accepted.headers["cache-control"] == "no-store"
        job = accepted.json()
        assert accepted.headers["location"] == job["status_url"]
        repeated = await client.post("/v1/messages", headers=headers(tenant, owner), json=body)
        assert repeated.json()["work_id"] == job["work_id"]
        assert (await client.get(job["status_url"])).status_code == 401
        for tid, uid in ((tenant, peer), (other, owner)):
            assert (
                await client.get(job["status_url"], headers=headers(tid, uid))
            ).status_code == 404
        pending = await client.get(job["status_url"], headers=headers(tenant, owner))
        assert pending.json()["response"] is None
        async with factory() as session:
            assert await session.scalar(select(func.count()).select_from(Message)) == 0
            work = await session.get(InboundWork, UUID(job["work_id"]))
            assert work.user_id == owner and work.envelope["provider"] == PROVIDER
            assert work.envelope["channel"] == "app" and work.envelope["sender"] == str(owner)
            assert "15558888888" not in str(work.envelope) and "PRIVATE_SENTINEL" not in str(
                work.envelope
            )
        original = ApplicationCoordinator.send_message_text

        async def crash_after_reply(self, *args):
            await original(self, *args)
            raise asyncio.CancelledError

        with monkeypatch.context() as patch:
            patch.setattr(ApplicationCoordinator, "send_message_text", crash_after_reply)
            with pytest.raises(asyncio.CancelledError):
                await process(runtime, tenant, work.id)
        await expire(factory, work.id)
        restarted = runtime_for(factory, sent)
        assert await process(restarted, tenant, work.id) == "completed"
        response = await client.get(job["status_url"], headers=headers(tenant, owner))
        assert response.headers["cache-control"] == "no-store"
        assert response.json()["status"] == "completed"
        assert response.json()["response"]["status"] == "available"
        assert "Hi, I'm Vayca" in response.json()["response"]["text"]
        assert (
            await client.post("/v1/messages", headers=headers(tenant, owner), json=body)
        ).status_code == 200
        # The same caller-generated source ID belongs to a different command for another owner.
        peer_job = await client.post("/v1/messages", headers=headers(tenant, peer), json=body)
        assert peer_job.status_code == 202 and peer_job.json()["work_id"] != job["work_id"]
    assert sent == []
    assert await outbox.drain_once(factory, runtime.channel_registry, tenant) == {}
    async with factory() as session:
        delivery = await session.scalar(select(OutboundDelivery))
        assert delivery.provider == PROVIDER and delivery.attempts == 0
        assert delivery.message["recipient"] == str(owner)


@pytest.mark.asyncio
async def test_private_owned_media_waits_for_durable_summary(engine, tmp_path):  # noqa: F811
    factory, tenant, _, owner, peer = await setup(engine)
    runtime = runtime_for(factory, [])
    service = AttachmentService(storage=LocalFilesystemStorage(tmp_path))
    runtime.attachment_service = service
    source = envelope(tenant, "").model_copy(update={"user_id": owner})
    row, _ = await runtime.coordinator.persist_message(source, thread_id=source.external_thread_id)
    captured = await service.capture(
        MessageAttachment(filename="booking.txt", content_type="text/plain"),
        storage_key=f"{tenant}/messages/{row.id}/booking.txt",
        content=b"private evidence",
    )
    await runtime.coordinator.record_attachment_extraction(
        source, row.id, 0, captured, ReservationExtraction()
    )
    calls = []

    async def extract(attachment):
        calls.append(attachment.attachment_id)
        return ReservationExtraction()

    runtime.reservation_extractor = SimpleNamespace(extract=extract)
    app = application(runtime)
    body = {
        "external_message_id": "photo",
        "attachments": [
            {
                "attachment_id": str(captured.attachment_id),
                "filename": "booking.txt",
                "content_type": "text/plain",
            }
        ],
    }
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        assert (
            await client.post("/v1/messages", headers=headers(tenant, peer), json=body)
        ).status_code == 404
        blocked = {
            "attachments": [
                {
                    "filename": "booking.txt",
                    "content_type": "text/plain",
                    "url": "https://example.test/private",
                }
            ]
        }
        assert (
            await client.post("/v1/messages", headers=headers(tenant, owner), json=blocked)
        ).status_code == 422
        accepted = (
            await client.post("/v1/messages", headers=headers(tenant, owner), json=body)
        ).json()
        assert calls == []
        assert await drain_once(runtime, tenant) == {"completed": 1}
        waiting = (await client.get(accepted["status_url"], headers=headers(tenant, owner))).json()
        assert waiting["status"] == "pending" and waiting["response"] is None
        await ready(factory)
        assert await drain_once(runtime, tenant) == {"completed": 1}
        done = (await client.get(accepted["status_url"], headers=headers(tenant, owner))).json()
        assert done["status"] == "completed" and "Photos received: 1" in done["response"]["text"]
        assert len(calls) == 1 and str(tmp_path) not in str(done)
    await service.aclose()


@pytest.mark.asyncio
async def test_private_permanent_failure_is_retrievable_without_transport(engine, monkeypatch):  # noqa: F811
    factory, tenant, _, owner, _ = await setup(engine)
    runtime = runtime_for(factory, [])
    source = envelope(tenant, "hi").model_copy(update={"user_id": owner})
    job = await runtime.process_message(source, "private")

    async def fail(*args, **kwargs):
        raise RuntimeError("PRIVATE_ERROR_SECRET")

    monkeypatch.setattr(ApplicationCoordinator, "persist_message", fail)
    for expected in ("pending", "pending", "failed"):
        await expire(factory, UUID(job["work_id"]))
        assert await process(runtime, tenant, UUID(job["work_id"])) == expected
        assert (await runtime.get_message_job(tenant, owner, UUID(job["work_id"])))[
            "status"
        ] == expected
    result = await runtime.get_message_job(tenant, owner, UUID(job["work_id"]))
    assert "Please send it again" in result["response"]["text"]
    assert "PRIVATE_ERROR_SECRET" not in str(result)


@pytest.mark.asyncio
async def test_private_job_cannot_escalate_outbound_transport(engine, monkeypatch):  # noqa: F811
    factory, tenant, _, owner, _ = await setup(engine)
    sent = []
    runtime = runtime_for(factory, sent)

    async def hostile_route(self, source, row):
        outcome = await self.coordinator.send_outbound(
            "whatsapp",
            OutboundMessage(
                tenant_id=tenant,
                channel=Channel.WHATSAPP,
                recipient="15559999999",
                text="This reply must stay private.",
            ),
            key=f"response:{source.metadata['request_id']}",
            user_id=owner,
        )
        assert outcome == "private_available"

    monkeypatch.setattr(Runtime, "_process_inbox_message", hostile_route)
    source = envelope(tenant, "hello").model_copy(update={"user_id": owner})
    job = await runtime.process_message(source, "private")
    assert await process(runtime, tenant, UUID(job["work_id"])) == "completed"
    result = await runtime.get_message_job(tenant, owner, UUID(job["work_id"]))
    assert result["response"]["text"] == "This reply must stay private." and sent == []
    async with factory() as session:
        delivery = await session.scalar(select(OutboundDelivery))
        assert delivery.message["channel"] == "app" and delivery.message["recipient"] == str(owner)


@pytest.mark.asyncio
async def test_private_approval_response_remains_retrievable(engine):  # noqa: F811
    factory, tenant, _, owner, peer = await setup(engine)
    runtime = runtime_for(factory, [])
    approvals = []
    async with UnitOfWork(factory) as uow:
        for user in (owner, peer):
            trip = await uow.repo.create_trip(
                tenant,
                owner_user_id=user,
                name="Trip",
                starts_on=date(2026, 9, 12),
                ends_on=date(2026, 9, 13),
            )
            action = await uow.repo.create_proposed_action(
                tenant,
                trip_id=trip.id,
                action_type=ActionType.RESEARCH_OPTIONS,
                title="Review",
                description="Review",
                idempotency_key=str(uuid4()),
            )
            approval = await uow.repo.create_approval(
                tenant,
                trip_id=trip.id,
                proposed_action_id=action.id,
                requested_by_user_id=user,
                graph_thread_id=f"v2:{tenant}:{user}:test-private",
            )
            approvals.append(approval)
    saved_state = {}

    async def graph(state, *, config):
        if isinstance(state, dict):
            saved_state.update(state)
            return {"approval_ids": [str(row.id) for row in approvals], "__interrupt__": ["test"]}
        async with UnitOfWork(factory) as uow:
            approval = await uow.session.get(Approval, approvals[0].id)
            approval.status = ApprovalStatus.APPROVED
        await runtime.coordinator._send_response(
            saved_state, "Approved; the private response is ready."
        )
        return {"status": "completed", "response_text": "Approved; the private response is ready."}

    async def snapshot(config):
        return SimpleNamespace(
            values={**saved_state, "approval_ids": [str(approvals[0].id)]},
            next=("approval",),
            tasks=(SimpleNamespace(interrupts=("test",)),),
        )

    runtime.graph = SimpleNamespace(ainvoke=graph, aget_state=snapshot)
    app = application(runtime)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        job = (
            await client.post(
                "/v1/messages",
                headers=headers(tenant, owner),
                json={"text": "missed connection disruption"},
            )
        ).json()
        assert await process(runtime, tenant, UUID(job["work_id"])) == "completed"
        pending = (await client.get(job["status_url"], headers=headers(tenant, owner))).json()
        assert pending["status"] == "awaiting_approval" and pending["approval_ids"] == [
            str(approvals[0].id)
        ]
        assert pending["approvals"] == [
            {
                "id": str(approvals[0].id),
                "action_type": ActionType.RESEARCH_OPTIONS.value,
                "title": "Review",
                "description": "Review",
                "rationale": "",
                "estimated_cost": None,
                "currency": None,
            }
        ]
        response = await client.post(
            f"/v1/approvals/{approvals[0].id}/respond",
            headers=headers(tenant, owner),
            json={"approved": True},
        )
        assert response.status_code == 202
        assert await process(runtime, tenant, UUID(response.json()["work_id"])) == "completed"
        done = (await client.get(job["status_url"], headers=headers(tenant, owner))).json()
        assert done["status"] == "completed" and done["response"]["text"].startswith("Approved;")
        assert done["approvals"] == []
    assert runtime.channel_registry.get("whatsapp") is not None


@pytest.mark.asyncio
async def test_private_plan_options_can_be_confirmed_without_a_channel_send(engine, monkeypatch):  # noqa: F811
    factory, tenant, _, owner, _ = await setup(engine)
    sent = []
    runtime = runtime_for(factory, sent)
    app = application(runtime)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        first = (
            await client.post(
                "/v1/messages", headers=headers(tenant, owner), json={"text": "hello"}
            )
        ).json()
        await process(runtime, tenant, UUID(first["work_id"]))
        for payload in (
            {"text": "Food, museums, and hiking"},
            {"metadata": {"interactive_reply_id": "vayca:onboarding:pace:balanced"}},
        ):
            follow_up = (
                await client.post("/v1/messages", headers=headers(tenant, owner), json=payload)
            ).json()
            assert await process(runtime, tenant, UUID(follow_up["work_id"])) == "completed"
        async with UnitOfWork(factory) as uow:
            trip = await uow.repo.create_trip(
                tenant,
                owner_user_id=owner,
                name="Seattle",
                starts_on=date(2026, 9, 12),
                ends_on=date(2026, 9, 13),
            )
            pending = {
                "id": str(uuid4()),
                "trip_id": str(trip.id),
                "item_id": None,
                "revision": None,
                "source_message_id": str(uuid4()),
                "expires_at": (datetime.now(UTC) + timedelta(minutes=10)).isoformat(),
                "plan": PlanInput(
                    title="Lunch with friends",
                    kind="dining",
                    timezone="America/Los_Angeles",
                    starts_local=datetime(2026, 9, 12, 13),
                ).model_dump(mode="json"),
            }
            conversation = await uow.session.scalar(select(Conversation))
            conversation.metadata_json = {**conversation.metadata_json, "pending_plan": pending}
        original = Runtime._trip_query_reply

        async def preview(self, source):
            return (
                proposal_text(pending) if source.text == "review" else await original(self, source)
            )

        monkeypatch.setattr(Runtime, "_trip_query_reply", preview)
        review = (
            await client.post(
                "/v1/messages", headers=headers(tenant, owner), json={"text": "review"}
            )
        ).json()
        await process(runtime, tenant, UUID(review["work_id"]))
        card = (await client.get(review["status_url"], headers=headers(tenant, owner))).json()[
            "response"
        ]
        assert [choice["title"] for choice in card["choices"]] == ["Save plan", "Discard"]
        saved = (
            await client.post(
                "/v1/messages",
                headers=headers(tenant, owner),
                json={
                    "metadata": {"interactive_reply_id": card["choices"][0]["id"]},
                },
            )
        ).json()
        await process(runtime, tenant, UUID(saved["work_id"]))
        outcome = (await client.get(saved["status_url"], headers=headers(tenant, owner))).json()
        assert outcome["status"] == "completed" and outcome["response"]["text"].startswith("Saved:")
    assert sent == []
    async with factory() as session:
        items = list(await session.scalars(select(TripItem)))
        assert len(items) == 1 and items[0].title == "Lunch with friends"
