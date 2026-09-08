"""Shared durable inbox/reply loop for standalone and Cloud Run processes."""

import asyncio

from vayca_agent.logging import get_logger, log_request
from vayca_agent.services.inbox import drain_once
from vayca_agent.services.outbox import drain_once as drain_replies
from vayca_agent.services.readiness import record_poll


async def poll(container, tenant_id, *, once=False):
    while True:
        counts = await drain_once(container.coordinator, tenant_id)
        await record_poll(container.session_factory, tenant_id, "inbox")
        replies = await drain_replies(
            container.session_factory, container.channel_registry, tenant_id
        )
        await record_poll(container.session_factory, tenant_id, "delivery")
        for role, outcomes in (("inbox", counts), ("delivery", replies)):
            if outcomes:
                log_request(
                    get_logger(), "worker_poll", tenant_id=tenant_id, role=role, outcomes=outcomes
                )
        if once:
            return
        await asyncio.sleep(2)
