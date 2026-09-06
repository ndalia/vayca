"""Process one tenant's durable inbox and replies; can invoke providers and send messages."""

import argparse
import asyncio
from uuid import UUID

from vayca_agent.config import get_settings
from vayca_agent.main import _default_container
from vayca_agent.services.inbox import drain_once
from vayca_agent.services.outbox import drain_once as drain_replies
from vayca_agent.services.readiness import record_poll


async def run(tenant_id: UUID, once: bool):
    container = await _default_container(get_settings())
    try:
        while True:
            counts = await drain_once(container.coordinator, tenant_id)
            await record_poll(container.session_factory, tenant_id, "inbox")
            replies = await drain_replies(
                container.session_factory, container.channel_registry, tenant_id
            )
            await record_poll(container.session_factory, tenant_id, "delivery")
            if counts or replies:
                print(
                    f"inbox_poll tenant_id={tenant_id} work={counts} delivery={replies}", flush=True
                )
            if once:
                return
            await asyncio.sleep(2)
    finally:
        await container.aclose()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tenant-id", type=UUID, required=True)
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args()
    asyncio.run(run(args.tenant_id, args.once))


if __name__ == "__main__":
    main()
