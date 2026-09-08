"""Bounded dependency probes; no provider calls or user content in responses."""

import asyncio
import os
import tempfile
from datetime import timedelta
from pathlib import Path

from sqlalchemy import exists, func, literal, select, union
from sqlalchemy.dialects.postgresql import insert

from vayca_agent.db.models import (
    ChannelIdentity,
    InboundWork,
    MonitoringSubscription,
    OutboundDelivery,
    WorkerHeartbeat,
)

# ponytail: a completed poll older than two minutes is unhealthy, including slow batches.
# Split batches or tune this bound alongside worker poll intervals if workloads grow.
WORKER_MAX_AGE = timedelta(seconds=120)


async def record_poll(factory, tenant_id, role):
    async with factory() as session, session.begin():
        await session.execute(
            insert(WorkerHeartbeat)
            .values(tenant_id=tenant_id, role=role, completed_at=func.clock_timestamp())
            .on_conflict_do_update(
                index_elements=["tenant_id", "role"],
                set_={"completed_at": func.clock_timestamp()},
            )
        )


def _storage_probe(root):
    # Probe only a newly-created private sentinel, never an existing media key.
    with tempfile.TemporaryFile(dir=Path(root).expanduser()) as stream:
        stream.write(b"vayca-readiness")
        stream.flush()
        os.fsync(stream.fileno())
        stream.seek(0)
        if stream.read() != b"vayca-readiness":
            raise OSError("storage round trip failed")


async def _database_probe(factory, configured_tenant):
    required = []
    for role, model, condition in (
        ("inbox", InboundWork, InboundWork.status.in_(("pending", "running"))),
        (
            "delivery",
            OutboundDelivery,
            OutboundDelivery.status.in_(("pending", "retry", "sending")),
        ),
        ("monitor", MonitoringSubscription, MonitoringSubscription.status == "active"),
    ):
        required.append(select(model.tenant_id, literal(role).label("role")).where(condition))
    for role in ("inbox", "delivery"):
        required.append(select(ChannelIdentity.tenant_id, literal(role).label("role")))
        if configured_tenant is not None:
            required.append(
                select(literal(configured_tenant).label("tenant_id"), literal(role).label("role"))
            )
    needed = union(*required).subquery()
    recent = exists(
        select(WorkerHeartbeat.tenant_id).where(
            WorkerHeartbeat.tenant_id == needed.c.tenant_id,
            WorkerHeartbeat.role == needed.c.role,
            WorkerHeartbeat.completed_at >= func.clock_timestamp() - WORKER_MAX_AGE,
            WorkerHeartbeat.completed_at <= func.clock_timestamp(),
        )
    )
    async with factory() as session:
        # Also require current inbox/outbox columns, not merely a reachable SQL server.
        await session.execute(select(InboundWork).limit(0))
        await session.execute(select(OutboundDelivery).limit(0))
        return not await session.scalar(select(exists(select(needed.c.tenant_id).where(~recent))))


async def check_readiness(container):
    checks = {"database": "unavailable", "storage": "unavailable", "workers": "unavailable"}

    async def database():
        try:
            async with asyncio.timeout(2):
                healthy = await _database_probe(
                    container.session_factory,
                    getattr(container.settings, "whatsapp_tenant_id", None),
                )
            checks.update(database="ok", workers="ok" if healthy else "stale_or_missing")
        except Exception:
            pass  # Public probes must not expose DSNs, paths, tenant IDs or SQL errors.

    async def storage():
        try:
            async with asyncio.timeout(2):
                if getattr(container.settings, "storage_provider", "local") == "gcs":
                    await asyncio.to_thread(container.coordinator.attachment_service.storage.probe)
                else:
                    await asyncio.to_thread(_storage_probe, container.settings.local_storage_path)
            checks["storage"] = "ok"
        except Exception:
            pass

    await asyncio.gather(database(), storage())
    return checks
