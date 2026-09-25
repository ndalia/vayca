"""Photo restart/batch proof against disposable Postgres, without live OCR or sends."""

import asyncio
import importlib
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from uuid import UUID

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import func, select
from tests.integration.test_channel_linking import envelope, setup
from tests.integration.test_inbox import expire, runtime_for
from tests.integration.test_postgres_persistence import engine, pytestmark  # noqa: F401

from vayca_agent.db.models import (
    AuditLog,
    InboundWork,
    Message,
    OutboundDelivery,
    PhotoBatch,
    TripItem,
)
from vayca_agent.db.session import InboxLeaseLost, UnitOfWork, active_inbox
from vayca_agent.domain.enums import TripItemKind
from vayca_agent.domain.messages import MessageAttachment
from vayca_agent.providers.storage import LocalFilesystemStorage
from vayca_agent.services import photo_inbox
from vayca_agent.services.attachment_service import AttachmentService
from vayca_agent.services.coordinator import ApplicationCoordinator
from vayca_agent.services.inbox import drain_once, process, receive
from vayca_agent.services.reservation_extractor import (
    ReservationDocumentExtraction,
    ReservationExtraction,
)


def photo_runtime(factory, sent, directory, calls):
    runtime = runtime_for(factory, sent)

    async def download(media_id):
        calls.append(("download", media_id))
        if media_id == "bad":
            raise RuntimeError("PRIVATE_PROVIDER_ERROR")
        return SimpleNamespace(content=b"private-photo", content_type="image/jpeg", size_bytes=13)

    async def document(attachment, *, reference_datetime):
        calls.append(("extract", attachment.filename))
        undated = attachment.filename == "connection.jpg"
        return ReservationDocumentExtraction(
            reservations=[
                ReservationExtraction(
                    kind=TripItemKind.FLIGHT,
                    external_id="DL102" if undated else "DL101",
                    departure_airport="ATL" if undated else "SEA",
                    arrival_airport="STL" if undated else "ATL",
                    departure_date=None if undated else date(2026, 9, 12),
                    starts_at=None if undated else datetime(2026, 9, 12, 13, tzinfo=UTC),
                    ends_at=None if undated else datetime(2026, 9, 12, 18, tzinfo=UTC),
                    departure_time_local="15:00" if undated else "06:00",
                    arrival_time_local="16:00" if undated else "14:00",
                )
            ]
        )

    runtime.channel_registry.get("whatsapp").download_attachment = download
    runtime.attachment_service = AttachmentService(storage=LocalFilesystemStorage(directory))
    runtime.reservation_extractor = SimpleNamespace(extract_document=document)
    return runtime


async def queue(runtime, tenant, owner, names=("flight",), source=None):
    source = source or envelope(tenant, "").model_copy(
        update={
            "user_id": owner,
            "attachments": [
                MessageAttachment(
                    filename=f"{name}.jpg", content_type="image/jpeg", external_id=name
                )
                for name in names
            ],
        }
    )
    result = await receive(
        runtime.coordinator,
        source,
        "whatsapp",
        source.external_message_id,
        {},
        source.external_thread_id,
    )
    return UUID(result["work_id"]), source


async def ready(factory):
    async with UnitOfWork(factory) as uow:
        for batch in await uow.session.scalars(select(PhotoBatch)):
            batch.ready_at = datetime.now(UTC) - timedelta(seconds=1)


@pytest.mark.asyncio
async def test_trip_card_photo_bypasses_the_photo_summary_batch(engine):  # noqa: F811
    factory, tenant, _, owner, _ = await setup(engine)
    runtime = runtime_for(factory, [])
    source = envelope(tenant, "Make a trip card for my Paris photo").model_copy(
        update={
            "user_id": owner,
            "attachments": [
                MessageAttachment(
                    filename="paris.jpg", content_type="image/jpeg", external_id="photo"
                )
            ],
        }
    )

    queued = await receive(
        runtime.coordinator,
        source,
        "whatsapp",
        source.external_message_id,
        {},
        source.external_thread_id,
    )

    async with UnitOfWork(factory) as uow:
        work = await uow.session.get(InboundWork, UUID(queued["work_id"]))
        batches = await uow.session.scalars(
            select(PhotoBatch).where(
                PhotoBatch.tenant_id == tenant,
                PhotoBatch.user_id == owner,
            )
        )
        assert work.result["trip_card"] is True
        assert batches.all() == []


@pytest.mark.asyncio
@pytest.mark.parametrize("crash", ["storage", "capture", "document", "canonical"])
async def test_photo_restart_checkpoints_and_fenced_idempotent_apply(
    engine,  # noqa: F811
    tmp_path,
    monkeypatch,
    crash,
):
    factory, tenant, other, owner, _ = await setup(engine)
    sent, calls, scopes = [], [], []
    runtime = photo_runtime(factory, sent, tmp_path, calls)
    work_id, _ = await queue(runtime, tenant, owner)
    checkpoint = photo_inbox.checkpoint
    apply = ApplicationCoordinator.record_attachment_extraction
    capture = AttachmentService.capture

    async def interrupt_capture(self, *args, **kwargs):
        result = await capture(self, *args, **kwargs)
        if crash == "storage":
            scopes.append(active_inbox.get())
            raise asyncio.CancelledError
        return result

    async def interrupt_checkpoint(coordinator, state=None):
        result = await checkpoint(coordinator, state)
        media = (state or {}).get("media", {}).get("0", {})
        if (crash == "capture" and "stored" in media) or (
            crash == "document" and "document" in media
        ):
            scopes.append(active_inbox.get())
            raise asyncio.CancelledError
        return result

    async def interrupt_apply(self, *args, **kwargs):
        result = await apply(self, *args, **kwargs)
        if crash == "canonical":
            scopes.append(active_inbox.get())
            raise asyncio.CancelledError
        return result

    with monkeypatch.context() as patch:
        patch.setattr(photo_inbox, "checkpoint", interrupt_checkpoint)
        patch.setattr(ApplicationCoordinator, "record_attachment_extraction", interrupt_apply)
        patch.setattr(AttachmentService, "capture", interrupt_capture)
        with pytest.raises(asyncio.CancelledError):
            await process(runtime, tenant, work_id)
    assert sent == []
    assert await process(runtime, other, work_id) == "not_found"
    await expire(factory, work_id)
    restarted = photo_runtime(factory, sent, tmp_path, calls)
    assert await process(restarted, tenant, work_id) == "completed"
    assert [kind for kind, _ in calls].count("download") == 1
    assert [kind for kind, _ in calls].count("extract") == 1
    token = active_inbox.set(scopes[0])
    try:
        with pytest.raises(InboxLeaseLost):
            await photo_inbox.checkpoint(runtime.coordinator, {"media_done": True})
    finally:
        active_inbox.reset(token)
    async with factory() as session:
        assert await session.scalar(select(func.count()).select_from(TripItem)) == 1
        message = await session.scalar(select(Message))
        assert len(message.metadata_json["reservation_extractions"]) == 1
        assert len(message.metadata_json["extraction_receipts"]) == 1
        assert (
            await session.scalar(
                select(func.count())
                .select_from(AuditLog)
                .where(AuditLog.event_type == "flight_draft_refreshed")
            )
            == 0
        )
    await ready(factory)
    if crash == "storage":
        from vayca_agent.services import runtime as runtime_module

        monkeypatch.setattr(
            runtime_module, "_attachment_reply", lambda *args, **kwargs: "Flight\n" * 1000
        )
    assert await drain_once(restarted, tenant) == {"completed": 1}
    assert len(sent) == 1 and "Photos received: 1" in sent[0].text
    if crash == "storage":
        assert len(sent[0].text) < 4000 and "for all flight details" in sent[0].text
    assert await drain_once(restarted, tenant) == {}
    await runtime.attachment_service.aclose()
    await restarted.attachment_service.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize("send_boundary", ["before", "after"])
async def test_batch_reconciles_undated_connection_counts_failure_and_recovers_summary(
    engine,  # noqa: F811
    tmp_path,
    monkeypatch,
    send_boundary,
):
    factory, tenant, _, owner, _ = await setup(engine)
    sent, calls = [], []
    runtime = photo_runtime(factory, sent, tmp_path, calls)
    one, source = await queue(runtime, tenant, owner, ("connection",))
    assert await process(runtime, tenant, one) == "completed"
    async with factory() as session:
        batch = await session.scalar(select(PhotoBatch))
        first_ready = batch.ready_at
    assert (await queue(runtime, tenant, owner, source=source))[0] == one
    async with factory() as session:
        assert (await session.get(PhotoBatch, batch.id)).ready_at == first_ready
    # One bad photo must not prevent a later photo in the same message being extracted.
    two, _ = await queue(runtime, tenant, owner, ("bad", "flight"))
    for expected in ("pending", "pending", "failed"):
        await expire(factory, two)
        assert await process(runtime, tenant, two) == expected
    assert calls.count(("extract", "flight.jpg")) == 1
    assert sent == []
    assert await drain_once(runtime, tenant) == {}  # Quiet window has not elapsed.
    await ready(factory)
    await photo_inbox.schedule(runtime, tenant)
    async with factory() as session:
        summary = await session.scalar(
            select(InboundWork).where(InboundWork.provider == photo_inbox.SUMMARY_PROVIDER)
        )
    send = ApplicationCoordinator.send_message_text

    async def after_send(self, *args):
        if send_boundary == "after":
            await send(self, *args)
        raise asyncio.CancelledError

    with monkeypatch.context() as patch:
        patch.setattr(ApplicationCoordinator, "send_message_text", after_send)
        with pytest.raises(asyncio.CancelledError):
            await process(runtime, tenant, summary.id)
    await expire(factory, summary.id)
    restarted = photo_runtime(factory, sent, tmp_path, calls)
    from vayca_agent.services import runtime as runtime_module

    def no_rerender(*args, **kwargs):
        pytest.fail("saved summary must not be regenerated")

    monkeypatch.setattr(runtime_module, "_attachment_reply", no_rerender)
    assert await process(restarted, tenant, summary.id) == "completed"
    assert len(sent) == 1
    assert all(
        value in sent[0].text
        for value in ("DL101", "DL102", "Photos received: 3", "1 unreadable", "0 unlinked")
    ), sent[0].text
    async with factory() as session:
        items = list(await session.scalars(select(TripItem)))
        assert len(items) == 2 and len({item.trip_id for item in items}) == 1
        assert next(item for item in items if item.external_id == "DL102").metadata_json[
            "date_inferred"
        ]
        assert (await session.get(PhotoBatch, batch.id)).status == "completed"
        assert await session.scalar(select(func.count()).select_from(OutboundDelivery)) == 1
    later, _ = await queue(runtime, tenant, owner)
    async with factory() as session:
        assert (await session.get(InboundWork, later)).result["batch_id"] != str(batch.id)
    await runtime.attachment_service.aclose()
    await restarted.attachment_service.aclose()


@pytest.mark.asyncio
async def test_summary_preserves_photo_text_and_extracted_flights(engine, tmp_path):  # noqa: F811
    factory, tenant, _, owner, _ = await setup(engine)
    sent, calls = [], []
    runtime = photo_runtime(factory, sent, tmp_path, calls)
    first_source = envelope(tenant, "Can you help me plan this trip?").model_copy(
        update={
            "user_id": owner,
            "attachments": [
                MessageAttachment(
                    filename="flight.jpg", content_type="image/jpeg", external_id="flight"
                )
            ],
        }
    )
    first, _ = await queue(
        runtime,
        tenant,
        owner,
        source=first_source,
    )
    second_source = envelope(tenant, "This is St. Louis, not Chicago.").model_copy(
        update={
            "user_id": owner,
            "metadata": {"reply_to_id": "last-message"},
            "attachments": [
                MessageAttachment(
                    filename="connection.jpg",
                    content_type="image/jpeg",
                    external_id="connection",
                )
            ],
        }
    )
    second, _ = await queue(
        runtime,
        tenant,
        owner,
        source=second_source,
    )
    assert await process(runtime, tenant, first) == "completed"
    assert await process(runtime, tenant, second) == "completed"
    async with factory() as session:
        messages = list(
            await session.scalars(
                select(Message).where(
                    Message.tenant_id == tenant,
                    Message.external_message_id.in_(
                        [first_source.external_message_id, second_source.external_message_id]
                    ),
                )
            )
        )
        assert {message.external_message_id: message.text for message in messages} == {
            first_source.external_message_id: first_source.text,
            second_source.external_message_id: second_source.text,
        }
    await ready(factory)
    await photo_inbox.schedule(runtime, tenant)
    async with factory() as session:
        summary = await session.scalar(
            select(InboundWork).where(InboundWork.provider == photo_inbox.SUMMARY_PROVIDER)
        )
        assert summary.envelope["text"] == (
            "Can you help me plan this trip?\nThis is St. Louis, not Chicago."
        )
        assert summary.envelope["metadata"] == {
            "channel_adapter": "whatsapp",
            "reply_to_id": "last-message",
        }
    assert await process(runtime, tenant, summary.id) == "completed"
    assert all(value in sent[0].text for value in ("DL101", "DL102"))
    await runtime.attachment_service.aclose()


@pytest.mark.asyncio
async def test_batch_ownership_and_nondestructive_migration(engine, tmp_path):  # noqa: F811
    migration = importlib.import_module("migrations.versions.0007_photo_batches")

    def migrate(connection, direction):
        with Operations.context(MigrationContext.configure(connection)):
            getattr(migration, direction)()

    async with engine.begin() as connection:
        for direction in ("upgrade", "downgrade", "upgrade"):
            await connection.run_sync(migrate, direction)
    factory, tenant, other, owner, peer = await setup(engine)
    runtime = photo_runtime(factory, [], tmp_path, [])
    (one, _), (two, _), (three, _) = await asyncio.gather(
        queue(runtime, tenant, owner), queue(runtime, tenant, peer), queue(runtime, tenant, owner)
    )
    async with factory() as session:
        batches = list(await session.scalars(select(PhotoBatch)))
        assert len(batches) == 2 and {batch.user_id for batch in batches} == {owner, peer}
        assert set(next(batch for batch in batches if batch.user_id == owner).work_ids) == {
            str(one),
            str(three),
        }
        assert next(batch for batch in batches if batch.user_id == peer).work_ids == [str(two)]
    assert await process(runtime, other, one) == "not_found"
    async with engine.begin() as connection:
        with pytest.raises(RuntimeError, match="Photo batches exist"):
            await connection.run_sync(migrate, "downgrade")
    await runtime.attachment_service.aclose()


@pytest.mark.asyncio
async def test_attachment_indexes_have_distinct_trip_ids_and_home_prompt_replays(engine):  # noqa: F811
    factory, tenant, _, owner, _ = await setup(engine)
    coordinator = ApplicationCoordinator(factory)
    source = envelope(tenant, "").model_copy(update={"user_id": owner})
    message, _ = await coordinator.persist_message(source, thread_id=source.external_thread_id)
    results = []
    for index in (0, 1):
        result = await coordinator.record_attachment_extraction(
            source,
            message.id,
            index,
            MessageAttachment(filename=f"{index}.jpg", content_type="image/jpeg"),
            ReservationExtraction(
                kind=TripItemKind.FLIGHT,
                external_id=f"DL10{index}",
                departure_date=date(2026, 9, 12),
            ),
            separate_trip=True,
        )
        results.append(result)
    assert results[0]["trip_id"] != results[1]["trip_id"]
    prompt = await coordinator.home_base_prompt(source, source_id="batch-one")
    assert prompt and await coordinator.home_base_prompt(source, source_id="batch-one") == prompt
    assert await coordinator.home_base_prompt(source, source_id="batch-two") is None


@pytest.mark.asyncio
async def test_exhausted_summary_has_one_actionable_outbox_outcome(engine, tmp_path, monkeypatch):  # noqa: F811
    factory, tenant, _, owner, _ = await setup(engine)
    runtime = photo_runtime(factory, [], tmp_path, [])
    work_id, _ = await queue(runtime, tenant, owner)
    assert await process(runtime, tenant, work_id) == "completed"
    await ready(factory)
    await photo_inbox.schedule(runtime, tenant)
    async with factory() as session:
        summary = await session.scalar(
            select(InboundWork).where(InboundWork.provider == photo_inbox.SUMMARY_PROVIDER)
        )

    async def fail(*args):
        raise RuntimeError("PRIVATE_SUMMARY_ERROR")

    monkeypatch.setattr(photo_inbox, "summarize", fail)
    for expected in ("pending", "pending", "failed"):
        await expire(factory, summary.id)
        assert await process(runtime, tenant, summary.id) == expected
    assert await process(runtime, tenant, summary.id) == "failed"
    async with factory() as session:
        deliveries = list(await session.scalars(select(OutboundDelivery)))
        assert len(deliveries) == 1 and "couldn't prepare" in deliveries[0].message["text"]
        assert "PRIVATE" not in str(deliveries[0].message)
        assert (await session.scalar(select(PhotoBatch))).status == "completed"
    await runtime.attachment_service.aclose()
