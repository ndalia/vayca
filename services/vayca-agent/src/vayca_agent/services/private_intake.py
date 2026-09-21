"""Authenticated private message jobs and owner-only durable response retrieval."""

import json
import re
from uuid import NAMESPACE_URL, UUID, uuid5

from sqlalchemy import select

from vayca_agent.db.models import (
    Approval,
    Conversation,
    InboundWork,
    OutboundDelivery,
    PhotoBatch,
    ProposedAction,
    Trip,
)
from vayca_agent.db.repositories import NotFoundError, TenantScopeError
from vayca_agent.db.session import check_inbox_claim
from vayca_agent.domain.enums import ApprovalStatus, Channel
from vayca_agent.domain.messages import IncomingEnvelope, OutboundMessage

PROVIDER = "private-api"
EVENT_PROVIDER = "private-event"
APPROVAL_PROVIDER = "private-approval"


def private_work(work):
    return work is not None and (
        work.provider in {PROVIDER, EVENT_PROVIDER, APPROVAL_PROVIDER}
        or (work.provider == "internal-photo-summary" and work.envelope.get("provider") == PROVIDER)
    )


async def accept_event(runtime, event):
    from .inbox import receive

    if event.user_id is None:
        raise TenantScopeError("private events require an authenticated owner")
    payload_trip = event.payload.get("trip_id")
    trip_id = event.trip_id or (UUID(str(payload_trip)) if payload_trip else None)
    if event.trip_id and payload_trip and UUID(str(payload_trip)) != event.trip_id:
        raise ValueError("event and payload trips disagree")
    async with runtime.coordinator._unit_of_work() as uow:
        if await uow.repo.get_user(event.tenant_id, event.user_id) is None:
            raise TenantScopeError("private owner not available")
        if trip_id:
            trip = await uow.repo.get_trip(event.tenant_id, trip_id)
            if trip is None or trip.owner_user_id != event.user_id:
                raise NotFoundError("event trip not available")
    source_id = str(
        uuid5(
            NAMESPACE_URL,
            json.dumps(
                [
                    EVENT_PROVIDER,
                    str(event.tenant_id),
                    str(event.user_id),
                    event.source_provider,
                    event.external_event_id,
                ]
            ),
        )
    )
    # Event observations are input data, never delivery or checkpoint authority.
    payload = {
        key: value
        for key, value in event.payload.items()
        if key
        not in {
            "request_id",
            "thread_id",
            "trip_id",
            "tenant_id",
            "user_id",
            "channel",
            "channel_adapter",
            "provider",
            "recipient",
            "sender",
            "reply_to_id",
        }
    }
    event = event.model_copy(
        update={"trip_id": trip_id, "external_event_id": source_id, "payload": payload}
    )
    envelope = IncomingEnvelope(
        tenant_id=event.tenant_id,
        user_id=event.user_id,
        channel=Channel.APP,
        provider=PROVIDER,
        external_message_id=source_id,
        external_thread_id=f"event:{source_id}",
        sender=str(event.user_id),
        timestamp=event.received_at,
        metadata={"request_id": source_id, "event": event.model_dump(mode="json")},
    )
    result = await receive(
        runtime.coordinator,
        envelope,
        EVENT_PROVIDER,
        source_id,
        {"source": EVENT_PROVIDER},
        envelope.external_thread_id,
    )
    return {**result, "delivery": "private", "status_url": f"/v1/message-jobs/{result['work_id']}"}


async def accept(runtime, envelope, thread_id):
    from .inbox import receive

    if envelope.user_id is None:
        raise TenantScopeError("private intake requires an authenticated owner")
    async with runtime.coordinator._unit_of_work() as uow:
        if await uow.repo.get_user(envelope.tenant_id, envelope.user_id) is None:
            raise TenantScopeError("private owner not available")
    for attachment in envelope.attachments:
        if (
            not attachment.attachment_id
            or attachment.url
            or attachment.external_id
            or attachment.storage_key
        ):
            raise ValueError(
                "private intake requires owned attachment IDs, not URLs or provider keys"
            )
        await runtime.coordinator.owned_attachment(
            envelope.tenant_id, envelope.user_id, attachment.attachment_id
        )
    metadata = {
        key: envelope.metadata[key]
        for key in (
            "conversation_id",
            "trip_id",
            "interactive_reply_id",
            "reply_to_id",
            "agent_lab_session_id",
            "agent_lab_mode",
            "agent_lab_transport",
            "mock_webhook",
            "mock_sender",
        )
        if key in envelope.metadata
    }
    # This internal scheduling marker is valid only inside the synthetic operator tenant.
    from .agent_lab import LAB_TENANT_ID

    if envelope.tenant_id == LAB_TENANT_ID and envelope.metadata.get("evaluation_inline") is True:
        metadata["evaluation_inline"] = True
    if metadata.get("conversation_id"):
        async with runtime.coordinator._unit_of_work() as uow:
            conversation = await uow.session.scalar(
                select(Conversation).where(
                    Conversation.tenant_id == envelope.tenant_id,
                    Conversation.owner_user_id == envelope.user_id,
                    Conversation.id == UUID(str(metadata["conversation_id"])),
                    Conversation.provider == PROVIDER,
                    Conversation.channel == Channel.APP,
                )
            )
            if conversation is None:
                raise TenantScopeError("private conversation not available")
            if (
                envelope.external_thread_id
                and envelope.external_thread_id != conversation.external_thread_id
            ):
                raise ValueError("conversation and external thread disagree")
            thread_id = conversation.external_thread_id or thread_id
    # Client message IDs are scoped before reaching the older provider-wide Message uniqueness key.
    source_id = str(
        uuid5(
            NAMESPACE_URL,
            f"private:{envelope.tenant_id}:{envelope.user_id}:{envelope.external_message_id}",
        )
    )
    metadata["request_id"] = source_id
    normalized = envelope.model_copy(
        update={
            "channel": Channel.APP,
            "provider": PROVIDER,
            "sender": str(envelope.user_id),
            "recipients": [],
            "external_message_id": source_id,
            "external_thread_id": envelope.external_thread_id or thread_id,
            "metadata": metadata,
        }
    )
    result = await receive(
        runtime.coordinator, normalized, PROVIDER, source_id, {"source": PROVIDER}, thread_id
    )
    return {**result, "delivery": "private", "status_url": f"/v1/message-jobs/{result['work_id']}"}


async def status(coordinator, tenant_id, user_id, work_id):
    from .outbox import delivery_key

    async with coordinator._unit_of_work() as uow:
        work = await uow.session.scalar(
            select(InboundWork).where(
                InboundWork.tenant_id == tenant_id,
                InboundWork.user_id == user_id,
                InboundWork.id == work_id,
                InboundWork.provider.in_((PROVIDER, EVENT_PROVIDER, APPROVAL_PROVIDER, "whatsapp")),
            )
        )
        if work is None:
            raise NotFoundError("message job not available")
        source = work
        whatsapp_work = (
            source.provider == "whatsapp" or source.envelope.get("provider") == "whatsapp"
        )
        delivery_provider = "whatsapp" if whatsapp_work else PROVIDER
        delivery_channel = Channel.WHATSAPP if whatsapp_work else Channel.APP
        delivery_recipient = (
            str(source.envelope.get("sender") or source.envelope.get("external_thread_id") or "")
            if whatsapp_work
            else str(user_id)
        )
        if work.envelope.get("attachments") and not work.result.get("vision_board"):
            batch = await uow.session.scalar(
                select(PhotoBatch).where(
                    PhotoBatch.tenant_id == tenant_id,
                    PhotoBatch.user_id == user_id,
                    PhotoBatch.id == UUID(work.result["batch_id"]),
                )
            )
            if batch is None:
                raise NotFoundError("photo batch not available")
            summary_id = uuid5(NAMESPACE_URL, f"vayca:photo-summary:{batch.id}")
            summary = await uow.session.scalar(
                select(InboundWork).where(
                    InboundWork.tenant_id == tenant_id,
                    InboundWork.user_id == user_id,
                    InboundWork.id == summary_id,
                    InboundWork.provider == "internal-photo-summary",
                )
            )
            if summary is None:
                return {
                    "work_id": str(work_id),
                    "status": "pending",
                    "delivery": "private",
                    "response": None,
                }
            work = summary
        delivery = None
        if work.result.get("delivery_id"):
            delivery = await uow.session.scalar(
                select(OutboundDelivery).where(
                    OutboundDelivery.tenant_id == tenant_id,
                    OutboundDelivery.user_id == user_id,
                    OutboundDelivery.id == UUID(work.result["delivery_id"]),
                    OutboundDelivery.provider == delivery_provider,
                )
            )
        request_key = (
            work.envelope.get("metadata", {}).get("request_id")
            or work.envelope["external_message_id"]
        )
        final = await uow.session.scalar(
            select(OutboundDelivery).where(
                OutboundDelivery.tenant_id == tenant_id,
                OutboundDelivery.user_id == user_id,
                OutboundDelivery.provider == delivery_provider,
                OutboundDelivery.dedupe_key
                == delivery_key(
                    user_id,
                    delivery_channel,
                    delivery_recipient,
                    f"response:{request_key}",
                ),
            )
        )
        delivery = final or delivery
        approvals = []
        ids = work.result.get("approval_ids", [])
        if ids:
            rows = await uow.session.execute(
                select(Approval.id, ProposedAction)
                .join(
                    Trip,
                    (Trip.id == Approval.trip_id) & (Trip.tenant_id == Approval.tenant_id),
                )
                .join(
                    ProposedAction,
                    (ProposedAction.id == Approval.proposed_action_id)
                    & (ProposedAction.tenant_id == Approval.tenant_id)
                    & (ProposedAction.trip_id == Approval.trip_id),
                )
                .where(
                    Approval.tenant_id == tenant_id,
                    Trip.owner_user_id == user_id,
                    Approval.status == ApprovalStatus.PENDING,
                    Approval.id.in_([UUID(value) for value in ids]),
                )
            )
            approvals = [
                {
                    "id": str(approval_id),
                    "action_type": action.action_type.value,
                    "title": action.title,
                    "description": action.description,
                    "rationale": action.rationale,
                    "estimated_cost": str(action.estimated_cost)
                    if action.estimated_cost is not None
                    else None,
                    "currency": action.currency,
                }
                for approval_id, action in rows
            ]
        error = (
            (delivery.message.get("metadata", {}).get("error_code") if delivery else None)
            or work.result.get("graph_error_code")
            or work.error_code
        )
        outcome = "awaiting_approval" if approvals else work.status
        if error and outcome == "completed":
            outcome = "review" if error == "execution_requires_review" else "failed"
        return {
            "work_id": str(source.id),
            "status": outcome,
            "delivery": "whatsapp" if whatsapp_work else "private",
            "error_code": error,
            "approval_ids": [approval["id"] for approval in approvals],
            "approvals": approvals,
            "response": None
            if delivery is None
            else {
                "text": delivery.message["text"],
                "status": "available",
                "choices": delivery.message.get("metadata", {}).get("whatsapp_choices", []),
                "action": delivery.message.get("metadata", {}).get("whatsapp_cta"),
            },
        }


async def graph_outcome(runtime, envelope, result):
    ids = []
    for value in result.get("approval_ids", [])[:100]:
        try:
            ids.append(UUID(str(value)))
        except ValueError:
            continue
    async with runtime.coordinator._unit_of_work() as uow:
        work = await check_inbox_claim(uow.session)
        approvals = (
            list(
                await uow.session.scalars(
                    select(Approval.id)
                    .join(
                        Trip,
                        (Trip.id == Approval.trip_id) & (Trip.tenant_id == Approval.tenant_id),
                    )
                    .where(
                        Approval.tenant_id == envelope.tenant_id,
                        Trip.owner_user_id == envelope.user_id,
                        Approval.id.in_(ids),
                        Approval.status == ApprovalStatus.PENDING,
                    )
                )
            )
            if ids
            else []
        )
        code = result.get("error_code")
        outcome = {"approval_ids": [str(value) for value in approvals]}
        if isinstance(code, str) and re.fullmatch(r"[a-z_]{1,100}", code):
            outcome["graph_error_code"] = code
        work.result = {**work.result, **outcome}
        if work.stage == "reply_queued":
            return
    if approvals:
        key = f"approval-request:{envelope.metadata['request_id']}"
        await runtime.coordinator.send_outbound(
            PROVIDER,
            OutboundMessage(
                tenant_id=envelope.tenant_id,
                channel=Channel.APP,
                recipient=str(envelope.user_id),
                text="Review and approve this request before any changes are made.",
            ),
            key=key,
            user_id=envelope.user_id,
        )
    else:
        await runtime.coordinator.send_message_text(
            envelope,
            str(
                result.get("response_text") or "I couldn't complete this request. Please try again."
            )[:10000],
        )
