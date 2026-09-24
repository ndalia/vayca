"""Durable delivery tests on disposable PostgreSQL with fake network transports."""

import asyncio
import importlib
import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import UUID, uuid4

import httpx
import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from langgraph.checkpoint.memory import MemorySaver
from sqlalchemy import func, select
from tests.integration.test_channel_linking import envelope, setup
from tests.integration.test_postgres_persistence import engine, pytestmark  # noqa: F401

from vayca_agent.channels.registry import ChannelRegistry
from vayca_agent.channels.whatsapp import WhatsAppChannelAdapter
from vayca_agent.db.models import ChannelLinkChallenge, OutboundDelivery
from vayca_agent.db.session import UnitOfWork, create_session_factory
from vayca_agent.domain.enums import Channel
from vayca_agent.domain.messages import MessageAttachment, OutboundMessage, SendResult
from vayca_agent.graph import GraphDependencies, build_graph
from vayca_agent.services.channel_linking import issue_challenge, redeem_challenge
from vayca_agent.services.coordinator import ApplicationCoordinator
from vayca_agent.services.outbox import dispatch, drain_once, enqueue, record_whatsapp_status
from vayca_agent.services.runtime import Runtime, _message_input


async def queue(factory, tenant, key, user=None, text="Trip ready"):
    async with UnitOfWork(factory) as uow:
        row, _ = await enqueue(
            uow.repo,
            "whatsapp",
            OutboundMessage(
                tenant_id=tenant,
                channel=Channel.WHATSAPP,
                recipient="15550000001",
                text=text,
            ),
            key=key,
            user_id=user,
        )
        return row.id


async def set_row(factory, delivery_id, **values):
    async with UnitOfWork(factory) as uow:
        row = await uow.session.get(OutboundDelivery, delivery_id)
        for key, value in values.items():
            setattr(row, key, value)


@pytest.mark.asyncio
async def test_restart_concurrency_tenant_scope_and_callback_order(engine):  # noqa: F811
    factory, tenant, other, owner, peer = await setup(engine)
    first, duplicate = await asyncio.gather(
        queue(factory, tenant, "first", owner), queue(factory, tenant, "first", owner)
    )
    assert first == duplicate
    assert first == await queue(factory, tenant, "first", owner, text="Replay changed text")
    peer_id = await queue(factory, tenant, "first", peer)
    other_id = await queue(factory, other, "first")
    assert len({first, peer_id, other_id}) == 3
    sent = []
    started, release = asyncio.Event(), asyncio.Event()

    async def send(message):
        sent.append(message)
        started.set()
        await release.wait()
        return SendResult(channel=Channel.WHATSAPP, accepted=True, external_message_id="provider-1")

    registry = ChannelRegistry({"whatsapp": SimpleNamespace(send=send)})
    assert await dispatch(factory, registry, other, first) == "not_found"
    active = asyncio.create_task(dispatch(factory, registry, tenant, first))
    await started.wait()
    assert await dispatch(factory, registry, tenant, first) == "sending"
    # Status can beat the HTTP response; it is retained and reconciled on acceptance.
    assert not await record_whatsapp_status(
        factory, tenant, "provider-1", "15550000001", "delivered"
    )
    release.set()
    assert await active == "delivered"
    restarted_factory = create_session_factory(engine)
    assert await dispatch(restarted_factory, registry, tenant, first) == "delivered"
    assert len(sent) == 1 and sent[0].text == "Trip ready"
    assert sent[0].metadata["idempotency_key"] == f"delivery:{first}"
    assert not await record_whatsapp_status(factory, other, "provider-1", "15550000001", "read")
    assert not await record_whatsapp_status(factory, tenant, "provider-1", "15550000002", "read")
    for status in ("sent", "failed", "read", "delivered", "failed"):
        assert await record_whatsapp_status(factory, tenant, "provider-1", "15550000001", status)
    assert await dispatch(factory, registry, tenant, first) == "read"
    report = await ApplicationCoordinator(factory).get_telemetry(tenant, owner)
    assert report["deliveries"][0]["id"] == str(first)
    assert report["deliveries"][0]["status"] == "read"
    assert "15550000001" not in json.dumps(report)
    peer_report = await ApplicationCoordinator(factory).get_telemetry(tenant, peer)
    assert [row["id"] for row in peer_report["deliveries"]] == [str(peer_id)]
    async with factory() as session:
        assert (await session.get(OutboundDelivery, peer_id)).status == "pending"
        assert (await session.get(OutboundDelivery, other_id)).status == "pending"


@pytest.mark.asyncio
async def test_bounded_retries_uncertain_acceptance_and_expired_leases(engine):  # noqa: F811
    factory, tenant, _, owner, _ = await setup(engine)
    calls = []
    failure = httpx.ConnectError("PRIVATE_EXCEPTION_SENTINEL")

    async def send(message):
        calls.append(message)
        raise failure

    registry = ChannelRegistry({"whatsapp": SimpleNamespace(send=send)})
    retry = await queue(factory, tenant, "retry", owner)
    for attempt in range(5):
        await set_row(factory, retry, available_at=datetime.now(UTC) - timedelta(seconds=1))
        assert await dispatch(factory, registry, tenant, retry) == (
            "retry" if attempt < 4 else "failed"
        )
    assert await dispatch(factory, registry, tenant, retry) == "failed"
    assert len(calls) == 5
    for index, uncertain in enumerate((httpx.ReadTimeout("secret"), ValueError("bad response"))):
        failure = uncertain
        delivery_id = await queue(factory, tenant, f"unknown-{index}", owner)
        assert await dispatch(factory, registry, tenant, delivery_id) == "unknown"
        assert await dispatch(factory, registry, tenant, delivery_id) == "unknown"
    assert len(calls) == 7
    expired = await queue(factory, tenant, "expired", owner)
    await set_row(factory, expired, expires_at=datetime.now(UTC) - timedelta(seconds=1))
    assert await dispatch(factory, registry, tenant, expired) == "expired"
    lost = await queue(factory, tenant, "lost-worker", owner)
    await set_row(
        factory,
        lost,
        status="sending",
        attempts=1,
        claim_token=uuid4(),
        lease_expires_at=datetime.now(UTC) - timedelta(seconds=1),
    )
    assert await dispatch(factory, registry, tenant, lost) == "unknown"
    assert len(calls) == 7
    for code, expected in ((401, "failed"), (429, "retry"), (408, "unknown"), (500, "unknown")):
        failure = httpx.HTTPStatusError(
            "SECRET_SENTINEL",
            request=httpx.Request("POST", "https://example.com"),
            response=httpx.Response(code),
        )
        delivery_id = await queue(factory, tenant, f"http-{code}", owner)
        assert await dispatch(factory, registry, tenant, delivery_id) == expected
    # Actual cancellation after the lease commit leaves evidence; a restart never double-sends.
    began = asyncio.Event()

    async def hang(message):
        began.set()
        await asyncio.Event().wait()

    hung_registry = ChannelRegistry({"whatsapp": SimpleNamespace(send=hang)})
    cancelled = await queue(factory, tenant, "cancelled", owner)
    task = asyncio.create_task(dispatch(factory, hung_registry, tenant, cancelled))
    await began.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    await set_row(factory, cancelled, lease_expires_at=datetime.now(UTC) - timedelta(seconds=1))
    assert await dispatch(factory, registry, tenant, cancelled) == "unknown"
    assert len(calls) == 11
    async with factory() as session:
        rows = list(await session.scalars(select(OutboundDelivery)))
        assert "secret" not in str([r.last_error_code for r in rows]).lower()
        assert (await session.get(OutboundDelivery, retry)).last_error_code == "RETRY_EXHAUSTED"


@pytest.mark.asyncio
async def test_follow_up_waits_for_primary_delivery_acceptance(engine):  # noqa: F811
    factory, tenant, _, owner, _ = await setup(engine)
    attachment = MessageAttachment(
        filename="trip.jpg", content_type="image/jpeg", url="https://cdn.test/trip.jpg"
    )
    async with UnitOfWork(factory) as uow:
        primary, _ = await enqueue(
            uow.repo,
            "whatsapp",
            OutboundMessage(
                tenant_id=tenant,
                channel=Channel.WHATSAPP,
                recipient="15550000001",
                text="Trip photo card",
                attachments=[attachment],
            ),
            key="trip-card-primary",
            user_id=owner,
        )
        follow_up, _ = await enqueue(
            uow.repo,
            "whatsapp",
            OutboundMessage(
                tenant_id=tenant,
                channel=Channel.WHATSAPP,
                recipient="15550000001",
                text="Open trip",
                metadata={"requires_delivery_id": str(primary.id)},
            ),
            key="trip-card-follow-up",
            user_id=owner,
        )

    calls = []

    async def send(message):
        calls.append(message.text)
        if len(calls) == 1:
            raise httpx.ConnectError("connection failed")
        return SendResult(
            channel=Channel.WHATSAPP, accepted=True, external_message_id=f"sent-{len(calls)}"
        )

    registry = ChannelRegistry({"whatsapp": SimpleNamespace(send=send)})
    assert await drain_once(factory, registry, tenant) == {"retry": 1, "waiting": 1}
    assert calls == ["Trip photo card"]

    due = datetime.now(UTC) - timedelta(seconds=1)
    await set_row(factory, primary.id, available_at=due)
    await set_row(factory, follow_up.id, available_at=due)
    assert await drain_once(factory, registry, tenant) == {"accepted": 2}
    assert calls == ["Trip photo card", "Trip photo card", "Open trip"]


@pytest.mark.asyncio
async def test_link_confirmation_survives_commit_crash_and_connect_failure(engine):  # noqa: F811
    factory, tenant, _, owner, _ = await setup(engine)
    coordinator = ApplicationCoordinator(factory)
    challenge = await issue_challenge(coordinator, tenant, owner, "15550000001")
    incoming = envelope(tenant, challenge["message"])
    # Process stops after canonical commit, before any attempt to send.
    result = await redeem_challenge(coordinator, incoming, incoming.external_message_id)
    delivery_id = UUID(result["delivery_id"])
    calls = []

    async def send(message):
        calls.append(message)
        if len(calls) == 1:
            raise httpx.ConnectTimeout("not transmitted")
        return SendResult(channel=Channel.WHATSAPP, accepted=True, external_message_id="reply-1")

    registry = ChannelRegistry({"whatsapp": SimpleNamespace(send=send)})
    restarted = Runtime(
        ApplicationCoordinator(create_session_factory(engine), channel_registry=registry),
        graph=None,
    )
    replay = await restarted.process_webhook(
        provider="whatsapp",
        webhook_id=incoming.external_message_id,
        payload={"text": incoming.text},
        envelope=incoming,
        thread_id="phone",
    )
    assert replay["status"] == "duplicate" and replay["delivery_status"] == "retry"
    await set_row(factory, delivery_id, available_at=datetime.now(UTC) - timedelta(seconds=1))
    assert await drain_once(factory, registry, tenant) == {"accepted": 1}
    assert await drain_once(factory, registry, tenant) == {}
    assert len(calls) == 2 and "is linked" in calls[-1].text
    async with factory() as session:
        assert await session.scalar(select(func.count()).select_from(OutboundDelivery)) == 1
        row = await session.get(ChannelLinkChallenge, UUID(challenge["challenge_id"]))
        assert row.consumed_at is not None
        delivery = await session.get(OutboundDelivery, delivery_id)
        assert challenge["message"].split()[-1] not in json.dumps(delivery.message)


@pytest.mark.asyncio
async def test_whatsapp_graph_reply_reaches_meta_once_across_restart(engine):  # noqa: F811
    factory, tenant, _, owner, _ = await setup(engine)
    requests = []

    def send(request):
        requests.append(request)
        return httpx.Response(200, json={"messages": [{"id": "reply-1"}]})

    async with httpx.AsyncClient(transport=httpx.MockTransport(send)) as client:
        adapter = WhatsAppChannelAdapter(
            access_token="test",
            phone_number_id="phone-1",
            app_secret="test",
            verify_token="test",
            client=client,
        )
        registry = ChannelRegistry({"whatsapp": adapter})
        source = envelope(tenant, "Test").model_copy(
            update={
                "user_id": owner,
                "metadata": {"channel_adapter": "whatsapp"},
            }
        )
        for _ in range(2):
            coordinator = ApplicationCoordinator(
                create_session_factory(engine), channel_registry=registry
            )
            graph = build_graph(
                MemorySaver(), dependencies=GraphDependencies(respond=coordinator.respond)
            )
            await graph.ainvoke(
                _message_input(source, SimpleNamespace(id=uuid4()), thread_id="test-thread"),
                config={"configurable": {"thread_id": "test-thread"}},
            )
        assert len(requests) == 1
        assert json.loads(requests[0].content)["to"] == source.sender


@pytest.mark.asyncio
async def test_outbox_migration_refuses_discarding_delivery_evidence(engine):  # noqa: F811
    migration = importlib.import_module("migrations.versions.0005_outbound_deliveries")

    def migrate(connection, direction):
        with Operations.context(MigrationContext.configure(connection)):
            getattr(migration, direction)()

    async with engine.begin() as connection:
        await connection.run_sync(migrate, "upgrade")
        await connection.run_sync(migrate, "downgrade")
        await connection.run_sync(migrate, "upgrade")
    factory, tenant, _, owner, _ = await setup(engine)
    await queue(factory, tenant, "keep", owner)
    async with engine.begin() as connection:
        with pytest.raises(RuntimeError, match="Delivery records exist"):
            await connection.run_sync(migrate, "downgrade")
