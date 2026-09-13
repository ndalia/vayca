"""Native Postgres/media recovery rehearsal on an explicitly disposable database."""

import asyncio
import hashlib
import os
import shutil
import subprocess
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest
from langgraph.graph import StateGraph
from sqlalchemy import select, update
from tests.integration.test_channel_linking import envelope, setup
from tests.integration.test_inbox import queued, runtime_for
from tests.integration.test_postgres_persistence import engine, pytestmark  # noqa: F401

from vayca_agent.db.checkpoints import checkpoint_saver
from vayca_agent.db.models import InboundWork, Message, OutboundDelivery, Trip
from vayca_agent.db.repositories import NotFoundError, TenantScopeError
from vayca_agent.db.session import UnitOfWork
from vayca_agent.domain.enums import Channel
from vayca_agent.domain.messages import MessageAttachment, OutboundMessage
from vayca_agent.providers.storage import LocalFilesystemStorage
from vayca_agent.services.attachment_service import AttachmentService
from vayca_agent.services.inbox import process
from vayca_agent.services.outbox import dispatch, enqueue
from vayca_agent.services.reservation_extractor import ReservationExtraction


def _hashes(root):
    return {
        str(path.relative_to(root)): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in root.rglob("*")
        if path.is_file()
    }


def _postgres_executables(tool):
    candidates = []
    executable = shutil.which(tool)
    if executable:
        candidates.append(Path(executable))
    for pattern in (
        f"postgresql*/bin/{tool}",
        f"*/bin/{tool}",
    ):
        for root in (
            Path("/opt/homebrew/opt"),
            Path("/usr/local/opt"),
            Path("/usr/lib/postgresql"),
        ):
            candidates.extend(root.glob(pattern))
    return list(dict.fromkeys(str(path) for path in candidates if path.is_file()))


def _postgres(tool, args, url):
    executables = _postgres_executables(tool)
    assert executables, f"{tool} is required for the recovery release gate"
    # Never pass a credential-bearing URL on argv or inherit an operator's PG* settings.
    env = {
        "PATH": os.defpath,
        "PGHOST": url.host,
        "PGPORT": str(url.port or 5432),
        "PGDATABASE": url.database,
        "PGUSER": url.username,
        "PGCONNECT_TIMEOUT": "5",
    }
    if url.password:
        env["PGPASSWORD"] = url.password
    result = None
    for executable in executables:
        result = subprocess.run([executable, *args], env=env, capture_output=True, timeout=30)
        if result.returncode == 0:
            return
        error = result.stderr.decode(errors="replace").lower()
        if "server version mismatch" not in error and "unsupported version" not in error:
            break
    detail = result.stderr.decode(errors="replace").strip() if result else ""
    assert result and result.returncode == 0, (
        f"{tool} failed during disposable recovery rehearsal" + (f": {detail}" if detail else "")
    )


def _graph(saver):
    builder = StateGraph(dict)
    builder.add_node("save", lambda state: state)
    builder.set_entry_point("save")
    builder.set_finish_point("save")
    return builder.compile(checkpointer=saver)


@pytest.mark.asyncio
async def test_native_database_and_media_restore_preserves_scope_and_uncertainty(engine, tmp_path):  # noqa: F811
    url = engine.url
    assert url.host in {"localhost", "127.0.0.1"} and url.database in {
        "vayca_test",
        "vayca_intake_test_0904",
    }, "Recovery rehearsal refuses any database outside the disposable allowlist"
    factory, tenant, other, owner, peer = await setup(engine)
    source_root = tmp_path / "media"
    media = LocalFilesystemStorage(source_root)
    service = AttachmentService(storage=media)
    sent = []
    runtime = runtime_for(factory, sent)
    source = envelope(tenant, "Synthetic booking").model_copy(update={"user_id": owner})
    message, _ = await runtime.coordinator.persist_message(
        source, thread_id=source.external_thread_id
    )
    attachment = await service.capture(
        MessageAttachment(filename="ticket.txt", content_type="text/plain"),
        storage_key=f"{tenant}/messages/{message.id}/ticket.txt",
        content=b"synthetic flight evidence",
    )
    await runtime.coordinator.record_attachment_extraction(
        source, message.id, 0, attachment, ReservationExtraction()
    )
    await service.aclose()
    work_id = await queued(runtime, tenant, owner)
    async with UnitOfWork(factory) as uow:
        trip = await uow.repo.create_trip(
            tenant,
            owner_user_id=owner,
            name="Recovery trip",
            starts_on=date(2026, 9, 12),
            ends_on=date(2026, 9, 13),
        )
        delivery, _ = await enqueue(
            uow.repo,
            "whatsapp",
            OutboundMessage(
                tenant_id=tenant,
                channel=Channel.WHATSAPP,
                recipient="15550000001",
                text="Synthetic reply",
            ),
            key="recovery-reply",
            user_id=owner,
        )
        delivery.status = "unknown"
        delivery.last_error_code = "WORKER_LOST_DURING_SEND"
        work = await uow.session.get(InboundWork, work_id)
        work.stage = "reply_queued"
        work.result = {"delivery_id": str(delivery.id)}
        work.status = "running"
        work.lease_expires_at = datetime.now(UTC) - timedelta(seconds=1)

    dsn = url.render_as_string(hide_password=False)
    config = {"configurable": {"thread_id": f"recovery:{tenant}:{owner}"}}
    checkpoint_value = {"tenant_id": str(tenant), "owner_id": str(owner), "trip_id": str(trip.id)}
    async with checkpoint_saver(dsn) as saver:
        await saver.setup()
        await _graph(saver).ainvoke(checkpoint_value, config)

    # All synthetic writers are stopped. A real bundle requires the same quiescence.
    bundle = tmp_path / "backup"
    bundle.mkdir(mode=0o700)
    archive = bundle / "database.dump"
    descriptor = os.open(archive, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    os.close(descriptor)
    await engine.dispose()
    await asyncio.to_thread(
        _postgres,
        "pg_dump",
        ["--format=custom", "--no-owner", "--no-privileges", "--file", str(archive)],
        url,
    )
    shutil.copytree(source_root, bundle / "media")
    manifest = _hashes(source_root)
    assert _hashes(bundle / "media") == manifest
    dump_digest = hashlib.sha256(archive.read_bytes()).hexdigest()

    # Recoverable media loss and damaged synthetic state make this an actual restore.
    source_root.rename(tmp_path / "unavailable-media")
    async with factory() as session, session.begin():
        await session.execute(update(Trip).where(Trip.id == trip.id).values(name="Damaged state"))
        await session.execute(
            update(Message).where(Message.id == message.id).values(attachments=[])
        )
    with pytest.raises(NotFoundError):
        await runtime.coordinator.owned_attachment(tenant, owner, attachment.attachment_id)
    await engine.dispose()
    assert hashlib.sha256(archive.read_bytes()).hexdigest() == dump_digest
    await asyncio.to_thread(
        _postgres,
        "pg_restore",
        [
            "--clean",
            "--if-exists",
            "--no-owner",
            "--no-privileges",
            "--exit-on-error",
            "--dbname",
            url.database,
            str(archive),
        ],
        url,
    )
    shutil.copytree(bundle / "media", source_root)
    assert _hashes(source_root) == manifest

    restarted_runtime = runtime_for(factory, sent)
    restarted = restarted_runtime.coordinator
    restored = await restarted.owned_attachment(tenant, owner, attachment.attachment_id)
    assert (
        await LocalFilesystemStorage(source_root).get(restored.storage_key)
        == b"synthetic flight evidence"
    )
    assert (await restarted.get_trip(tenant, owner, trip.id))["trip"]["name"] == "Recovery trip"
    for tid, uid in ((tenant, peer), (other, owner)):
        with pytest.raises(NotFoundError):
            await restarted.owned_attachment(tid, uid, attachment.attachment_id)
    with pytest.raises(TenantScopeError):
        await restarted.get_trip(tenant, peer, trip.id)
    assert await restarted.get_trip(other, owner, trip.id) is None
    assert (
        await dispatch(factory, restarted_runtime.channel_registry, tenant, delivery.id)
        == "unknown"
    )
    assert sent == []
    async with factory() as session:
        work = await session.get(InboundWork, work_id)
        assert work.stage == "reply_queued" and work.result["delivery_id"] == str(delivery.id)
        assert (
            await session.scalar(
                select(OutboundDelivery.status).where(OutboundDelivery.id == delivery.id)
            )
        ) == "unknown"
    assert await process(restarted_runtime, tenant, work_id) == "completed"
    assert sent == []
    async with factory() as session:
        assert (await session.get(InboundWork, work_id)).status == "completed"
        assert len((await session.scalars(select(OutboundDelivery))).all()) == 1
    async with checkpoint_saver(dsn) as saver:
        assert (await _graph(saver).aget_state(config)).values == checkpoint_value
        assert (
            await _graph(saver).aget_state(
                {"configurable": {"thread_id": f"recovery:{tenant}:{peer}"}}
            )
        ).values == {}
        await saver.adelete_thread(config["configurable"]["thread_id"])
