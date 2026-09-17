"""Real inbox/outbox transactions, deterministic crash points, no external calls."""

import asyncio
import hashlib
import hmac
import importlib
import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import UUID, uuid4

import httpx
import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import func, inspect, select
from tests.integration.test_channel_linking import envelope, setup
from tests.integration.test_postgres_persistence import engine, pytestmark  # noqa: F401

from vayca_agent.api.dependencies import AppContainer
from vayca_agent.channels.registry import ChannelRegistry
from vayca_agent.channels.whatsapp import WhatsAppChannelAdapter
from vayca_agent.config import Settings
from vayca_agent.db.models import AuditLog, InboundWork, Message, OutboundDelivery, WebhookEvent
from vayca_agent.db.repositories import Repository
from vayca_agent.db.session import InboxLeaseLost, UnitOfWork, active_inbox, create_session_factory
from vayca_agent.domain.messages import SendResult
from vayca_agent.main import create_app
from vayca_agent.services.coordinator import ApplicationCoordinator
from vayca_agent.services.inbox import drain_once, process, receive
from vayca_agent.services.runtime import Runtime


def runtime_for(factory, sent):
    async def send(message):
        sent.append(message)
        return SendResult(channel=message.channel, accepted=True, external_message_id=str(uuid4()))

    return Runtime(
        ApplicationCoordinator(
            factory,
            channel_registry=ChannelRegistry(
                {
                    "whatsapp": SimpleNamespace(send=send),
                }
            ),
        ),
        graph=None,
    )


async def queued(runtime, tenant, owner, text="Hi Vayca", message_id=None):
    source = envelope(tenant, text).model_copy(update={"user_id": owner})
    if message_id:
        source = source.model_copy(update={"external_message_id": message_id})
    result = await receive(
        runtime.coordinator,
        source,
        "whatsapp",
        source.external_message_id,
        {"text": text},
        source.external_thread_id,
    )
    return UUID(result["work_id"])


async def expire(factory, work_id, **values):
    async with UnitOfWork(factory) as uow:
        row = await uow.session.get(InboundWork, work_id)
        row.lease_expires_at = datetime.now(UTC) - timedelta(seconds=1)
        row.available_at = datetime.now(UTC) - timedelta(seconds=1)
        for key, value in values.items():
            setattr(row, key, value)


@pytest.mark.asyncio
@pytest.mark.parametrize("message_type", ["text", "image"])
async def test_signed_receipt_queues_and_fresh_worker_replies_once(
    engine,  # noqa: F811
    message_type,
    tmp_path,
):
    factory, tenant, _, owner, _ = await setup(engine)
    sent = []
    runtime = runtime_for(factory, sent)
    adapter = WhatsAppChannelAdapter(
        access_token="test", phone_number_id="phone-1", app_secret="secret", verify_token="verify"
    )
    settings = Settings(
        _env_file=None, app_env="test", whatsapp_tenant_id=tenant, whatsapp_user_id=owner
    )
    app = create_app(
        settings=settings,
        container=AppContainer(
            settings=settings,
            coordinator=runtime,
            channel_registry=ChannelRegistry({"whatsapp": adapter}),
        ),
    )
    raw = json.dumps(
        {
            "entry": [
                {
                    "changes": [
                        {
                            "field": "messages",
                            "value": {
                                "metadata": {"phone_number_id": "phone-1"},
                                "messages": [
                                    {
                                        "id": "inbox-http",
                                        "from": "15550000001",
                                        "type": message_type,
                                        "timestamp": "1788444000",
                                        "text": {"body": "Hi Vayca"},
                                        "image": {"id": "flight", "mime_type": "image/jpeg"},
                                    }
                                ],
                            },
                        }
                    ]
                }
            ]
        }
    ).encode()
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        assert (await client.post("/webhooks/whatsapp", content=raw)).status_code == 401
        signature = "sha256=" + hmac.new(b"secret", raw, hashlib.sha256).hexdigest()
        first = await client.post(
            "/webhooks/whatsapp", content=raw, headers={"X-Hub-Signature-256": signature}
        )
        second = await client.post(
            "/webhooks/whatsapp", content=raw, headers={"X-Hub-Signature-256": signature}
        )
        assert first.status_code == second.status_code == 200
        assert first.json()["results"][0]["work_id"] == second.json()["results"][0]["work_id"]
    await adapter.aclose()
    assert sent == []  # No model or send in the webhook request.
    async with factory() as session:
        assert await session.scalar(select(func.count()).select_from(Message)) == 0
        receipt = await session.scalar(select(WebhookEvent))
        assert receipt.processing_status.value == "received"
        work = await session.scalar(select(InboundWork))
        assert work.user_id != owner  # No configured bootstrap takeover.
    restarted = runtime_for(create_session_factory(engine), sent)
    if message_type == "image":
        from tests.integration.test_photo_inbox import photo_runtime, ready

        restarted = photo_runtime(factory, sent, tmp_path, [])
    assert await drain_once(restarted, tenant) == {"completed": 1}
    if message_type == "image":
        assert sent == []
        await ready(factory)
        assert await drain_once(restarted, tenant) == {"completed": 1}
        await restarted.attachment_service.aclose()
    assert await drain_once(restarted, tenant) == {}
    assert len(sent) == 1
    assert ("Hi, I'm Vayca" if message_type == "text" else "Photos received: 1") in sent[0].text
    async with factory() as session:
        assert await session.scalar(select(func.count()).select_from(Message)) == 1
        assert (await session.get(InboundWork, work.id)).stage == (
            "reply_queued" if message_type == "text" else "acting"
        )


@pytest.mark.asyncio
async def test_whatsapp_feedback_reacts_before_reply_processing(engine):  # noqa: F811
    factory, tenant, _, owner, _ = await setup(engine)
    sent, feedback = [], []
    runtime = runtime_for(factory, sent)

    async def typing(message_id):
        feedback.append(("typing", message_id))

    async def reaction(recipient, message_id):
        feedback.append(("reaction", recipient, message_id))

    runtime.coordinator.channel_registry = ChannelRegistry(
        {
            "whatsapp": SimpleNamespace(
                send=runtime.coordinator.channel_registry.get("whatsapp").send,
                send_typing_indicator=typing,
                send_reaction=reaction,
            )
        }
    )
    source = envelope(tenant, "Hi").model_copy(update={"user_id": owner})
    queued_result = await receive(
        runtime.coordinator,
        source,
        "whatsapp",
        source.external_message_id,
        {},
        source.external_thread_id,
    )
    assert feedback == [
        ("reaction", source.sender, source.external_message_id),
        ("typing", source.external_message_id),
    ]

    assert await process(runtime, tenant, UUID(queued_result["work_id"])) == "completed"
    assert feedback == [
        ("reaction", source.sender, source.external_message_id),
        ("typing", source.external_message_id),
    ]


@pytest.mark.asyncio
async def test_unsupported_provider_event_is_completed_without_user_reply(engine):  # noqa: F811
    factory, tenant, _, owner, _ = await setup(engine)
    sent = []
    runtime = runtime_for(factory, sent)
    source = envelope(tenant, "").model_copy(
        update={
            "user_id": owner,
            "metadata": {"message_type": "unsupported"},
        }
    )
    queued_result = await receive(
        runtime.coordinator,
        source,
        "whatsapp",
        source.external_message_id,
        {},
        source.external_thread_id,
    )

    assert await drain_once(runtime, tenant) == {"completed": 1}
    assert sent == []
    async with factory() as session:
        work = await session.get(InboundWork, UUID(queued_result["work_id"]))
        assert work.status == "completed"
        assert work.result["ignored"] == "unsupported_message_type"


@pytest.mark.asyncio
async def test_trip_list_query_replies_without_nested_inbox_lock(engine):  # noqa: F811
    factory, tenant, _, owner, _ = await setup(engine)
    sent = []
    runtime = runtime_for(factory, sent)
    async with factory() as session:
        repo = Repository(session)
        await repo.create_trip(
            tenant,
            owner_user_id=owner,
            name="Seattle",
            destination="SEA",
            starts_on=datetime(2026, 9, 10).date(),
            ends_on=datetime(2026, 9, 12).date(),
        )
        await session.commit()
    await queued(runtime, tenant, owner, "What are my trips")
    async with asyncio.timeout(3):
        assert await drain_once(runtime, tenant) == {"completed": 1}
    assert len(sent) == 1
    assert "Seattle" in sent[0].text


@pytest.mark.asyncio
async def test_owner_ordering_duplicate_body_and_isolation(engine, monkeypatch):  # noqa: F811
    factory, tenant, other, owner, peer = await setup(engine)
    sent = []
    runtime = runtime_for(factory, sent)
    one = await queued(runtime, tenant, owner, "one", "same-id")
    assert await queued(runtime, tenant, owner, "malicious replay", "same-id") == one
    two = await queued(runtime, tenant, owner, "two")
    independent = await queued(runtime, tenant, peer, "peer")
    started, release = asyncio.Event(), asyncio.Event()
    seen = []

    async def handle(self, source, row):
        seen.append(source.text)
        if source.text == "one":
            async with self.coordinator._unit_of_work():
                started.set()
                await release.wait()  # Hold the claim row to verify another poll skips its lock.
        await self.coordinator.send_message_text(source, source.text)

    monkeypatch.setattr(Runtime, "_process_inbox_message", handle)
    assert await process(runtime, other, one) == "not_found"
    task = asyncio.create_task(process(runtime, tenant, one))
    await started.wait()
    async with asyncio.timeout(1):
        assert await process(runtime, tenant, one) == "running"
    assert await process(runtime, tenant, two) == "pending"
    assert await drain_once(runtime, tenant, limit=1) == {"completed": 1}
    release.set()
    assert await task == "completed"
    assert await process(runtime, tenant, two) == "completed"
    assert seen == ["one", "peer", "two"]
    assert len(sent) == 3
    report = await runtime.coordinator.get_telemetry(tenant, peer)
    assert [item["id"] for item in report["inbox"]] == [str(independent)]
    assert "15550000001" not in json.dumps(report)


@pytest.mark.asyncio
async def test_safe_preparation_retry_and_reply_commit_recovery(engine, monkeypatch):  # noqa: F811
    factory, tenant, _, owner, _ = await setup(engine)
    sent = []
    runtime = runtime_for(factory, sent)
    work_id = await queued(runtime, tenant, owner)
    original = ApplicationCoordinator.persist_message

    async def fail(*args, **kwargs):
        raise RuntimeError("SECRET_SENTINEL")

    with monkeypatch.context() as patch:
        patch.setattr(ApplicationCoordinator, "persist_message", fail)
        assert await process(runtime, tenant, work_id) == "pending"
    assert sent == []
    await expire(factory, work_id)

    async def after_reply(self, source, row):
        await self.coordinator.send_message_text(source, "Saved reply")
        raise asyncio.CancelledError

    monkeypatch.setattr(Runtime, "_process_inbox_message", after_reply)
    with pytest.raises(asyncio.CancelledError):
        await process(runtime, tenant, work_id)
    assert ApplicationCoordinator.persist_message is original
    assert active_inbox.get() is None
    assert len(sent) == 1
    await expire(factory, work_id)
    assert (
        await process(runtime_for(create_session_factory(engine), sent), tenant, work_id)
        == "completed"
    )
    assert len(sent) == 1
    async with factory() as session:
        work = await session.get(InboundWork, work_id)
        assert "SECRET" not in str(work.error_code)
        assert await session.scalar(select(func.count()).select_from(OutboundDelivery)) == 1
    exhausted = await queued(runtime, tenant, owner, "retry limit")
    with monkeypatch.context() as patch:
        patch.setattr(ApplicationCoordinator, "persist_message", fail)
        for expected in ("pending", "pending", "failed"):
            await expire(factory, exhausted)
            assert await process(runtime, tenant, exhausted) == expected
    async with factory() as session:
        assert (await session.get(InboundWork, exhausted)).attempts == 3


@pytest.mark.asyncio
async def test_interrupted_mutation_not_reapplied_and_stale_worker_fenced(engine, monkeypatch):  # noqa: F811
    factory, tenant, _, owner, _ = await setup(engine)
    sent = []
    runtime = runtime_for(factory, sent)
    work_id = await queued(runtime, tenant, owner, "change my plan")
    scopes = []

    async def interrupted(self, source, row):
        scopes.append(active_inbox.get())
        async with self.coordinator._unit_of_work() as uow:
            await uow.repo.create_audit_log(
                tenant,
                event_type="test_mutation",
                actor_user_id=owner,
                entity_type="message",
                entity_id=row.id,
            )
        raise asyncio.CancelledError

    monkeypatch.setattr(Runtime, "_process_inbox_message", interrupted)
    with pytest.raises(asyncio.CancelledError):
        await process(runtime, tenant, work_id)
    await expire(factory, work_id)
    assert await process(runtime, tenant, work_id) == "review"
    assert await process(runtime, tenant, work_id) == "review"
    assert len(scopes) == 1
    token = active_inbox.set(scopes[0])
    try:
        with pytest.raises(InboxLeaseLost):
            async with runtime.coordinator._unit_of_work():
                pytest.fail("stale worker acquired authority")
    finally:
        active_inbox.reset(token)
    async with factory() as session:
        assert (
            await session.scalar(
                select(func.count())
                .select_from(AuditLog)
                .where(AuditLog.event_type == "test_mutation")
            )
            == 1
        )
        delivery = await session.scalar(select(OutboundDelivery))
        assert "processing was interrupted" in delivery.message["text"]


@pytest.mark.asyncio
async def test_legacy_receipts_and_migration_are_nondestructive(engine):  # noqa: F811
    migration = importlib.import_module("migrations.versions.0006_inbound_work")

    def migrate(connection, direction):
        with Operations.context(MigrationContext.configure(connection)):
            getattr(migration, direction)()

    async with engine.begin() as connection:
        await connection.run_sync(migrate, "upgrade")
        # Reverse the newer receipt FK before exercising the older table migration.
        source_migration = importlib.import_module(
            "migrations.versions.0008_inbound_source_identity"
        )

        def source_upgrade(connection, direction):
            with Operations.context(MigrationContext.configure(connection)):
                getattr(source_migration, direction)()

        await connection.run_sync(source_upgrade, "downgrade")
        await connection.run_sync(migrate, "downgrade")
        await connection.run_sync(migrate, "upgrade")
        await connection.run_sync(source_upgrade, "upgrade")
        indexes = await connection.run_sync(lambda conn: inspect(conn).get_indexes("inbound_work"))
        assert {"ix_inbound_work_owner", "ix_inbound_work_due"} <= {row["name"] for row in indexes}
    factory, tenant, _, owner, _ = await setup(engine)
    runtime = runtime_for(factory, [])
    source = envelope(tenant, "legacy").model_copy(update={"user_id": owner})
    async with UnitOfWork(factory) as uow:
        await uow.repo.record_webhook_event(tenant, provider="whatsapp", webhook_id="legacy")
    result = await receive(runtime.coordinator, source, "whatsapp", "legacy", {}, "phone")
    assert result["reason"] == "legacy_receipt_without_work"
    await queued(runtime, tenant, owner)
    async with engine.begin() as connection:
        with pytest.raises(RuntimeError, match="Inbox records exist"):
            await connection.run_sync(migrate, "downgrade")
