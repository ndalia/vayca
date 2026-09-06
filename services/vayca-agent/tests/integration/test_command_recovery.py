"""Real source-message alias and plan-decision transactions, no external traffic."""

import asyncio
import importlib
from datetime import UTC, date, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from tests.integration.test_channel_linking import envelope, setup
from tests.integration.test_inbox import expire, runtime_for
from tests.integration.test_postgres_persistence import engine, pytestmark  # noqa: F401

from vayca_agent.db.models import (
    AuditLog,
    Conversation,
    InboundWork,
    OutboundDelivery,
    PhotoBatch,
    TripItem,
    WebhookEvent,
)
from vayca_agent.db.session import UnitOfWork, active_inbox
from vayca_agent.domain.messages import MessageAttachment
from vayca_agent.services import outbox, plan_conversation
from vayca_agent.services.inbox import process, receive
from vayca_agent.services.outbox import drain_once as drain_replies
from vayca_agent.services.plans import PlanInput, save_plan


@pytest.mark.asyncio
async def test_receipt_aliases_converge_under_concurrency_and_complete_together(engine):  # noqa: F811
    factory, tenant, other, owner, peer = await setup(engine)
    sent = []
    runtime = runtime_for(factory, sent)
    source = envelope(tenant, "Hi Vayca").model_copy(update={"user_id": owner})

    async def deliver(identifier, candidate=source):
        return await receive(runtime.coordinator, candidate, "whatsapp", identifier, {}, "same")

    results = await asyncio.gather(*(deliver(f"delivery-{index}") for index in range(3)))
    work_id = UUID(results[0]["work_id"])
    assert {row["work_id"] for row in results} == {str(work_id)}
    changed = await deliver(
        "delivery-3", source.model_copy(update={"text": "replace the original"})
    )
    assert changed["work_id"] == str(work_id)
    with pytest.raises(ValueError, match="another owner"):
        await deliver("delivery-3", source.model_copy(update={"user_id": peer}))
    assert await process(runtime, other, work_id) == "not_found"
    assert await process(runtime, tenant, work_id) == "completed"
    assert len(sent) == 1 and "Hi, I'm Vayca" in sent[0].text
    assert (await deliver("late-delivery"))["status"] == "completed"
    async with factory() as session:
        assert await session.scalar(select(func.count()).select_from(InboundWork)) == 1
        receipts = list(await session.scalars(select(WebhookEvent)))
        assert len(receipts) == 5
        assert all(
            row.work_id == work_id and row.processing_status.value == "processed"
            for row in receipts
        )
        assert (await session.get(InboundWork, work_id)).envelope["text"] == "Hi Vayca"
    with pytest.raises(IntegrityError):
        async with UnitOfWork(factory) as uow:
            foreign, _ = await uow.repo.record_webhook_event(
                other, provider="whatsapp", webhook_id="foreign"
            )
            foreign.work_id = work_id


@pytest.mark.asyncio
async def test_photo_source_alias_does_not_duplicate_batch_membership(engine):  # noqa: F811
    factory, tenant, _, owner, _ = await setup(engine)
    runtime = runtime_for(factory, [])
    source = envelope(tenant, "").model_copy(
        update={
            "user_id": owner,
            "attachments": [
                MessageAttachment(
                    filename="flight.jpg", content_type="image/jpeg", external_id="media-one"
                )
            ],
        }
    )
    results = await asyncio.gather(
        *(
            receive(
                runtime.coordinator,
                source,
                "whatsapp",
                f"alias-{index}",
                {},
                "same-thread",
            )
            for index in range(3)
        )
    )
    assert len({result["work_id"] for result in results}) == 1
    async with factory() as session:
        batch = await session.scalar(select(PhotoBatch))
        assert batch.work_ids == [results[0]["work_id"]]
        ready_at = batch.ready_at
    await receive(runtime.coordinator, source, "whatsapp", "alias-four", {}, "same-thread")
    async with factory() as session:
        assert (await session.get(PhotoBatch, batch.id)).ready_at == ready_at


@pytest.mark.asyncio
@pytest.mark.parametrize("decision", ["add", "edit", "discard"])
@pytest.mark.parametrize("fail_enqueue", [False, True])
async def test_plan_decision_and_reply_commit_together_before_worker_crash(
    engine,  # noqa: F811
    monkeypatch,
    decision,
    fail_enqueue,
):
    factory, tenant, _, owner, _ = await setup(engine)
    sent = []
    runtime = runtime_for(factory, sent)
    source = envelope(tenant, "").model_copy(update={"user_id": owner})
    await runtime.coordinator.persist_message(source, thread_id=source.external_thread_id)
    proposal_id = str(uuid4())
    plan = PlanInput(
        title="Lunch with friends",
        kind="dining",
        timezone="America/Los_Angeles",
        starts_local=datetime(2026, 9, 12, 13),
        duration_minutes=60,
    )
    async with UnitOfWork(factory) as uow:
        trip = await uow.repo.create_trip(
            tenant,
            owner_user_id=owner,
            name="Seattle",
            starts_on=date(2026, 9, 12),
            ends_on=date(2026, 9, 13),
        )
        existing = None
        if decision == "edit":
            existing = await save_plan(uow.repo, tenant, owner, trip.id, plan, request_id=uuid4())
        conversation = await uow.session.scalar(select(Conversation))
        conversation.metadata_json = {
            "pending_plan": {
                "id": proposal_id,
                "trip_id": str(trip.id),
                "item_id": existing["id"] if existing else None,
                "revision": existing["revision"] if existing else None,
                "source_message_id": str(source.envelope_id),
                "expires_at": (datetime.now(UTC) + timedelta(minutes=10)).isoformat(),
                "plan": plan.model_copy(update={"title": "Lunch updated"}).model_dump(mode="json"),
            }
        }
    source = source.model_copy(
        update={
            "external_message_id": str(uuid4()),
            "envelope_id": uuid4(),
            "metadata": {
                "interactive_reply_id": (
                    f"vayca:plan:{proposal_id}:{'discard' if decision == 'discard' else 'save'}"
                )
            },
        }
    )
    result = await receive(
        runtime.coordinator, source, "whatsapp", "confirm-one", {}, source.external_thread_id
    )
    if fail_enqueue:
        original_enqueue = outbox.enqueue

        async def unavailable(*args, **kwargs):
            if active_inbox.get() is not None:
                raise RuntimeError("simulated outbox failure")
            return await original_enqueue(*args, **kwargs)

        with monkeypatch.context() as patch:
            patch.setattr(outbox, "enqueue", unavailable)
            await process(runtime, tenant, UUID(result["work_id"]))
        async with factory() as session:
            conversation = await session.scalar(select(Conversation))
            assert conversation.metadata_json["pending_plan"]["id"] == proposal_id
            rows = list(await session.scalars(select(TripItem)))
            assert len(rows) == (1 if decision == "edit" else 0)
            if rows:
                assert rows[0].title == "Lunch with friends"
                assert rows[0].updated_at == datetime.fromisoformat(existing["revision"])
            assert not any(
                row.message["text"].startswith("Saved:")
                for row in await session.scalars(select(OutboundDelivery))
            )
        return
    original = plan_conversation.plan_reply

    async def crash_after_commit(*args):
        reply = await original(*args)
        assert reply.startswith("Saved:" if decision != "discard" else "Discarded")
        raise asyncio.CancelledError

    with monkeypatch.context() as patch:
        patch.setattr(plan_conversation, "plan_reply", crash_after_commit)
        with pytest.raises(asyncio.CancelledError):
            await process(runtime, tenant, UUID(result["work_id"]))
    assert sent == []
    async with factory() as session:
        assert (await session.get(InboundWork, UUID(result["work_id"]))).stage == "reply_queued"
        assert await session.scalar(select(func.count()).select_from(TripItem)) == (
            0 if decision == "discard" else 1
        )
        assert await session.scalar(select(func.count()).select_from(OutboundDelivery)) == 1
        row = await session.scalar(select(TripItem))
        revision = row.updated_at if row else None
    alias = await receive(
        runtime.coordinator, source, "whatsapp", "confirm-retry", {}, source.external_thread_id
    )
    assert alias["work_id"] == result["work_id"]
    await expire(factory, UUID(result["work_id"]))
    restarted = runtime_for(factory, sent)
    assert await process(restarted, tenant, UUID(result["work_id"])) == "completed"
    assert await drain_replies(factory, restarted.channel_registry, tenant) == {"accepted": 1}
    assert await drain_replies(factory, restarted.channel_registry, tenant) == {}
    assert len(sent) == 1 and "interrupted" not in sent[0].text
    async with factory() as session:
        row = await session.scalar(select(TripItem))
        assert (row.updated_at if row else None) == revision
        events = list(
            await session.scalars(
                select(AuditLog.event_type).where(AuditLog.event_type.like("agent.plan_%"))
            )
        )
        assert events.count("agent.plan_added") == (0 if decision == "discard" else 1)
        assert events.count("agent.plan_updated") == (1 if decision == "edit" else 0)


@pytest.mark.asyncio
async def test_source_migration_backfills_and_refuses_ambiguous_work(engine):  # noqa: F811
    migration = importlib.import_module("migrations.versions.0008_inbound_source_identity")

    def migrate(connection, direction):
        with Operations.context(MigrationContext.configure(connection)):
            getattr(migration, direction)()

    async with engine.begin() as connection:
        await connection.run_sync(migrate, "downgrade")
        await connection.run_sync(migrate, "upgrade")
    factory, tenant, _, owner, _ = await setup(engine)
    source = envelope(tenant, "legacy").model_copy(update={"user_id": owner})
    async with UnitOfWork(factory) as uow:
        work = InboundWork(
            tenant_id=tenant,
            user_id=owner,
            provider="whatsapp",
            webhook_id="old",
            envelope=source.model_dump(mode="json"),
            thread_id="thread",
            status="pending",
            stage="received",
            attempts=0,
            available_at=datetime.now(UTC),
            result={},
        )
        uow.session.add(work)
        await uow.repo.record_webhook_event(tenant, provider="whatsapp", webhook_id="old")
    async with engine.begin() as connection:
        await connection.run_sync(migrate, "upgrade")
    async with factory() as session:
        assert (await session.get(InboundWork, work.id)).source_key
        assert (await session.scalar(select(WebhookEvent))).work_id == work.id
    with pytest.raises(RuntimeError, match="Receipt mappings"):
        async with engine.begin() as connection:
            await connection.run_sync(migrate, "downgrade")
    async with UnitOfWork(factory) as uow:
        uow.session.add(
            InboundWork(
                tenant_id=tenant,
                user_id=owner,
                provider="whatsapp",
                webhook_id="ambiguous",
                envelope=source.model_dump(mode="json"),
                thread_id="thread",
                status="pending",
                stage="received",
                attempts=0,
                available_at=datetime.now(UTC),
                result={},
            )
        )
    with pytest.raises(RuntimeError, match="Duplicate source jobs"):
        async with engine.begin() as connection:
            await connection.run_sync(migrate, "upgrade")
