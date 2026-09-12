"""Process one tenant's durable inbox and replies; can invoke providers and send messages."""

import argparse
from uuid import UUID

from vayca_agent.config import get_settings
from vayca_agent.logging import run_process
from vayca_agent.services.agent_lab import LAB_TENANT_ID, AgentLab
from vayca_agent.services.worker import poll


async def run(tenant_id: UUID, once: bool):
    from vayca_agent.main import _default_container

    container = await _default_container(get_settings())
    try:
        settings = getattr(container, "settings", None)
        if getattr(settings, "agent_lab_only", False) and tenant_id == LAB_TENANT_ID:
            lab = AgentLab(container.coordinator)
            async with lab._uow() as uow:
                await lab._ensure_tenant(uow)
        await poll(container, tenant_id, once=once)
    finally:
        await container.aclose()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tenant-id", type=UUID, required=True)
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args()
    run_process(run(args.tenant_id, args.once))


if __name__ == "__main__":
    main()
