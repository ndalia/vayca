"""Adversarial checks use the same disposable PostgreSQL fixture as persistence tests."""

import asyncio
import importlib
from datetime import UTC, date, datetime
from uuid import UUID, uuid4

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from langgraph.checkpoint.memory import MemorySaver
from sqlalchemy import inspect
from tests.integration.test_postgres_persistence import engine, pytestmark  # noqa: F401

from vayca_agent.db.repositories import NotFoundError, Repository, TenantScopeError
from vayca_agent.db.session import create_session_factory
from vayca_agent.domain.enums import ActionType, Channel
from vayca_agent.domain.messages import IncomingEnvelope, MessageAttachment
from vayca_agent.graph import GraphDependencies, build_graph
from vayca_agent.graph.builder import scoped_thread_id, thread_config
from vayca_agent.providers.storage import LocalFilesystemStorage
from vayca_agent.services.attachment_service import AttachmentService
from vayca_agent.services.coordinator import ApplicationCoordinator
from vayca_agent.services.reservation_extractor import ReservationExtraction
from vayca_agent.services.runtime import Runtime


@pytest.mark.asyncio
async def test_conversation_scope_migration_and_nondestructive_rollback(engine):  # noqa: F811
    migration = importlib.import_module("migrations.versions.0003_conversation_owner_scope")

    def migrate(connection, direction):
        with Operations.context(MigrationContext.configure(connection)):
            getattr(migration, direction)()

    async with engine.begin() as connection:
        await connection.run_sync(migrate, "downgrade")
        await connection.run_sync(migrate, "upgrade")
        constraints = await connection.run_sync(
            lambda conn: inspect(conn).get_unique_constraints("conversations")
        )
        columns = next(
            item["column_names"]
            for item in constraints
            if item["name"] == "uq_conversations_external_thread"
        )
        assert "owner_user_id" in columns
    factory = create_session_factory(engine)
    async with factory() as session:
        repo = Repository(session)
        tenant = await repo.create_tenant("migration-test", "Migration test")
        for name in ("A", "B"):
            user = await repo.create_user(tenant.id, display_name=name)
            await repo.create_conversation(
                tenant.id, owner_user_id=user.id, external_thread_id="same"
            )
        await session.commit()
    async with engine.begin() as connection:
        with pytest.raises(RuntimeError, match="collide"):
            await connection.run_sync(migrate, "downgrade")
        constraints = await connection.run_sync(
            lambda conn: inspect(conn).get_unique_constraints("conversations")
        )
        assert "owner_user_id" in next(
            item["column_names"]
            for item in constraints
            if item["name"] == "uq_conversations_external_thread"
        )


@pytest.mark.asyncio
async def test_sender_conversation_checkpoint_and_attachment_ownership(engine, tmp_path):  # noqa: F811
    factory = create_session_factory(engine)
    async with factory() as session:
        repo = Repository(session)
        tenant = await repo.create_tenant("isolation", "Isolation")
        other_tenant = await repo.create_tenant("other-isolation", "Other")
        owner = await repo.create_user(tenant.id, display_name="Original owner")
        peer = await repo.create_user(tenant.id, display_name="Peer")
        outsider = await repo.create_user(other_tenant.id, display_name="Outsider")
        trip = await repo.create_trip(
            tenant.id,
            owner_user_id=owner.id,
            name="PRIVATE_SENTINEL",
            starts_on=date(2026, 9, 6),
            ends_on=date(2026, 9, 7),
        )
        await session.commit()
    coordinator = ApplicationCoordinator(factory)
    envelope = IncomingEnvelope(
        tenant_id=tenant.id,
        user_id=owner.id,
        channel=Channel.WHATSAPP,
        provider="whatsapp",
        external_message_id="first",
        external_thread_id="same-thread",
        sender="15550000001",
        timestamp=datetime.now(UTC),
    )
    first, duplicate = await asyncio.gather(
        *(coordinator.resolve_whatsapp_sender(envelope) for _ in range(2))
    )
    second = await coordinator.resolve_whatsapp_sender(
        envelope.model_copy(update={"sender": "15550000002"})
    )
    assert first.user_id == duplicate.user_id
    assert len({first.user_id, second.user_id, owner.id}) == 3
    assert await coordinator.get_latest_trip(tenant.id, first.user_id) is None
    assert (await coordinator.get_trip(tenant.id, owner.id, trip.id))["trip"][
        "name"
    ] == "PRIVATE_SENTINEL"

    a = envelope.model_copy(update={"channel": Channel.APP, "provider": "internal"})
    b = a.model_copy(
        update={"user_id": peer.id, "external_message_id": "peer", "envelope_id": uuid4()}
    )
    row_a, _ = await coordinator.persist_message(a, thread_id="same-thread")
    row_b, _ = await coordinator.persist_message(b, thread_id="same-thread")
    assert row_a.conversation_id != row_b.conversation_id
    async with factory() as session:
        repo = Repository(session)
        action = await repo.create_proposed_action(
            tenant.id,
            trip_id=trip.id,
            action_type=ActionType.RESEARCH_OPTIONS,
            title="Find dinner",
            description="Research",
            idempotency_key="approval-boundary",
        )
        key = scoped_thread_id(tenant.id, owner.id, row_a.conversation_id)
        approval = await repo.create_approval(
            tenant.id,
            trip_id=trip.id,
            proposed_action_id=action.id,
            requested_by_user_id=owner.id,
            graph_thread_id=key,
        )
        await session.commit()
    assert await coordinator.approval_thread(tenant.id, owner.id, approval.id) == key
    with pytest.raises(TenantScopeError):
        await coordinator.approval_thread(tenant.id, peer.id, approval.id)
    async with factory() as session:
        persisted = await Repository(session).get_approval(tenant.id, approval.id)
        persisted.graph_thread_id = "same-thread"
        await session.commit()
    with pytest.raises(TenantScopeError, match="legacy"):
        await coordinator.approval_thread(tenant.id, owner.id, approval.id)
    with pytest.raises(TenantScopeError):
        await coordinator.persist_message(
            b.model_copy(
                update={
                    "external_message_id": "foreign-conversation",
                    "metadata": {"conversation_id": str(row_a.conversation_id)},
                }
            ),
            thread_id="same-thread",
        )
    with pytest.raises(TenantScopeError):
        await coordinator.persist_message(
            b.model_copy(update={"external_message_id": "first"}), thread_id="same-thread"
        )

    storage = LocalFilesystemStorage(tmp_path)
    service = AttachmentService(storage=storage)
    try:
        captured = await service.capture(
            MessageAttachment(filename="trip.txt", content_type="text/plain"),
            storage_key=f"{tenant.id}/messages/{row_a.id}/trip.txt",
            content=b"PRIVATE_SENTINEL",
        )
        await coordinator.record_attachment_extraction(
            a, row_a.id, 0, captured, ReservationExtraction()
        )
        owned = await coordinator.owned_attachment(tenant.id, owner.id, captured.attachment_id)
        for extract in (service.extract, service.extract_text, service.extract_evidence):
            assert (await extract(owned)).text == "PRIVATE_SENTINEL"
        for tid, uid in ((tenant.id, peer.id), (other_tenant.id, outsider.id)):
            with pytest.raises(NotFoundError):
                await coordinator.owned_attachment(tid, uid, captured.attachment_id)
        reference = MessageAttachment(
            attachment_id=captured.attachment_id, filename="ignored.txt", content_type="text/plain"
        )

        class Extractor:
            async def extract(self, attachment):
                assert (await service.extract(attachment)).text == "PRIVATE_SENTINEL"
                return ReservationExtraction()

        runtime = Runtime(coordinator, None, service, Extractor())
        own_retry = a.model_copy(
            update={
                "attachments": [reference],
                "envelope_id": uuid4(),
                "external_message_id": "own-retry",
            }
        )
        result = await runtime.process_message(own_retry, thread_id="same-thread")
        from vayca_agent.db.models import InboundWork
        from vayca_agent.services.inbox import process

        assert result["status"] == "queued"
        assert await process(runtime, tenant.id, UUID(result["work_id"])) == "completed"
        async with factory() as session:
            work = await session.get(InboundWork, UUID(result["work_id"]))
            assert work.result["media"]["0"]["segments"]["0"]["result"]["stored"] is True
        foreign_retry = b.model_copy(
            update={
                "attachments": [reference],
                "envelope_id": uuid4(),
                "external_message_id": "foreign-retry",
            }
        )
        with pytest.raises(NotFoundError):
            await runtime.process_message(foreign_retry, thread_id="same-thread")
    finally:
        await service.aclose()

    async def load_context(request):
        raise RuntimeError("forced context failure")

    graph = build_graph(MemorySaver(), GraphDependencies(load_context=load_context))
    key_a = scoped_thread_id(tenant.id, owner.id, row_a.conversation_id)
    await graph.aupdate_state(
        thread_config(key_a),
        {
            "disruption_summary": "PRIVATE_SENTINEL",
            "proposed_action_ids": ["PRIVATE_SENTINEL"],
            "response_text": "PRIVATE_SENTINEL",
        },
    )
    runtime = Runtime(coordinator, graph)
    for index, (tid, uid) in enumerate(((tenant.id, peer.id), (other_tenant.id, outsider.id))):
        message = a.model_copy(
            update={
                "tenant_id": tid,
                "user_id": uid,
                "envelope_id": uuid4(),
                "external_message_id": f"graph-{index}",
                "text": "missed connection disruption",
            }
        )
        result = await runtime.process_message(message, thread_id="same-thread")
        await process(runtime, tid, UUID(result["work_id"]))
        result = await runtime.get_message_job(tid, uid, UUID(result["work_id"]))
        assert "PRIVATE_SENTINEL" not in str(result)
        assert "proposed_action_ids" not in result
        assert result["error_code"] == "load_context_failed"
