"""Drain one tenant's durable reply outbox; starting this worker can send messages."""

import argparse
import asyncio
from uuid import UUID

from vayca_agent.channels.registry import build_channel_registry
from vayca_agent.config import get_settings, validate_runtime_settings
from vayca_agent.db.session import create_engine, create_session_factory
from vayca_agent.logging import get_logger, log_request, run_process
from vayca_agent.services.outbox import drain_once
from vayca_agent.services.readiness import record_poll


async def run(tenant_id: UUID, once: bool):
    settings = get_settings()
    validate_runtime_settings(settings)
    engine = create_engine(settings.database_url)
    registry = build_channel_registry(settings)
    try:
        while True:
            counts = await drain_once(create_session_factory(engine), registry, tenant_id)
            await record_poll(create_session_factory(engine), tenant_id, "delivery")
            if counts:
                log_request(
                    get_logger(),
                    "worker_poll",
                    tenant_id=tenant_id,
                    role="delivery",
                    outcomes=counts,
                )
            if once:
                return
            await asyncio.sleep(2)
    finally:
        for name in registry.names():
            close = getattr(registry.require(name), "aclose", None)
            if close:
                await close()
        await engine.dispose()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tenant-id", type=UUID, required=True)
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args()
    run_process(run(args.tenant_id, args.once))


if __name__ == "__main__":
    main()
