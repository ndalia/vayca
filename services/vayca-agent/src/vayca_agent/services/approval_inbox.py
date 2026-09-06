"""Immutable private approval decisions, resumed from the persisted graph."""

import json
from datetime import UTC, datetime
from uuid import NAMESPACE_URL, UUID, uuid5

from langgraph.types import Command
from sqlalchemy import select

from vayca_agent.db.models import InboundWork
from vayca_agent.db.repositories import ApprovalAlreadyResolvedError, TenantScopeError
from vayca_agent.domain.enums import Channel
from vayca_agent.domain.messages import IncomingEnvelope
from vayca_agent.graph import thread_config

from .private_intake import APPROVAL_PROVIDER, PROVIDER


def check_snapshot(snapshot, tenant_id, user_id, approval_ids=None):
    values = snapshot.values
    if values.get("tenant_id") != str(tenant_id) or values.get("user_id") != str(user_id):
        raise TenantScopeError("approval checkpoint is outside owner scope")
    ids = sorted(str(UUID(value)) for value in values.get("approval_ids", []))
    if not ids or (approval_ids is not None and ids != approval_ids):
        raise ApprovalAlreadyResolvedError("approval checkpoint changed; request a new preview")
    return ids


async def accept(runtime, tenant_id, user_id, approval_id, command):
    from .inbox import receive

    answer = command.resume
    if not isinstance(answer, dict) or not isinstance(answer.get("approved"), bool):
        raise ValueError("approval requires an explicit boolean decision")
    decision = {
        "approved": answer["approved"],
        "response": str(answer.get("response") or "")[:10000],
    }
    thread_id = await runtime.coordinator.approval_thread(
        tenant_id, user_id, approval_id, require_pending=False
    )
    snapshot = await runtime.graph.aget_state(thread_config(thread_id))
    ids = check_snapshot(snapshot, tenant_id, user_id)
    if str(approval_id) not in ids:
        raise ApprovalAlreadyResolvedError("approval is no longer in the current preview")
    source_id = str(uuid5(NAMESPACE_URL, json.dumps([APPROVAL_PROVIDER, thread_id, ids])))
    async with runtime.coordinator._unit_of_work() as uow:
        previous = await uow.session.scalar(
            select(InboundWork).where(
                InboundWork.tenant_id == tenant_id,
                InboundWork.user_id == user_id,
                InboundWork.provider == APPROVAL_PROVIDER,
                InboundWork.webhook_id == source_id,
            )
        )
    if previous is None and not any(task.interrupts for task in snapshot.tasks):
        raise ApprovalAlreadyResolvedError("approval is not awaiting a decision")
    envelope = IncomingEnvelope(
        tenant_id=tenant_id,
        user_id=user_id,
        channel=Channel.APP,
        provider=PROVIDER,
        sender=str(user_id),
        external_message_id=source_id,
        external_thread_id=thread_id,
        timestamp=datetime.now(UTC),
        metadata={
            "request_id": snapshot.values["request_id"],
            "approval_id": str(approval_id),
            "approval_ids": ids,
            "decision": decision,
            "event_id": snapshot.values.get("event_id"),
        },
    )
    result = await receive(
        runtime.coordinator,
        envelope,
        APPROVAL_PROVIDER,
        source_id,
        {"source": APPROVAL_PROVIDER},
        thread_id,
    )
    async with runtime.coordinator._unit_of_work() as uow:
        saved = await uow.session.scalar(
            select(InboundWork).where(
                InboundWork.id == UUID(result["work_id"]),
                InboundWork.tenant_id == tenant_id,
                InboundWork.user_id == user_id,
                InboundWork.provider == APPROVAL_PROVIDER,
            )
        )
        if saved.envelope["metadata"]["decision"] != decision:
            raise ApprovalAlreadyResolvedError("a different decision was already accepted")
    return {**result, "delivery": "private", "status_url": f"/v1/message-jobs/{result['work_id']}"}


async def process(runtime, envelope):
    metadata = envelope.metadata
    thread_id = await runtime.coordinator.approval_thread(
        envelope.tenant_id,
        envelope.user_id,
        UUID(metadata["approval_id"]),
        require_pending=False,
    )
    if thread_id != envelope.external_thread_id:
        raise TenantScopeError("approval checkpoint changed")
    config = thread_config(thread_id)
    snapshot = await runtime.graph.aget_state(config)
    check_snapshot(snapshot, envelope.tenant_id, envelope.user_id, metadata["approval_ids"])
    if snapshot.values.get("request_id") != metadata["request_id"]:
        raise ApprovalAlreadyResolvedError("approval request changed")
    if not snapshot.next:
        return snapshot.values
    # Resume interrupts with the saved answer; continue other interrupted nodes without new input.
    command = (
        Command(resume=metadata["decision"])
        if any(task.interrupts for task in snapshot.tasks)
        else None
    )
    return await runtime.graph.ainvoke(command, config=config)
