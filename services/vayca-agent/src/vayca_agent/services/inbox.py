"""Durable webhook work, owner ordering, and fenced recovery."""

import asyncio
import hashlib
import json
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from sqlalchemy import and_, exists, func, or_, select, text
from sqlalchemy.orm import aliased

from vayca_agent.db.models import ExternalEvent, InboundWork, WebhookEvent
from vayca_agent.db.session import InboxLeaseLost, UnitOfWork, active_inbox, check_inbox_claim
from vayca_agent.domain.enums import Channel, EventProcessingStatus
from vayca_agent.domain.events import ExternalEvent as EventEnvelope
from vayca_agent.domain.messages import IncomingEnvelope, OutboundMessage

from . import photo_inbox
from .outbox import enqueue
from .private_intake import APPROVAL_PROVIDER, EVENT_PROVIDER


async def _send_whatsapp_feedback(coordinator, envelope, *, typing=False, reaction=False) -> None:
    if (
        envelope.provider != "whatsapp"
        or envelope.channel.value != "whatsapp"
        or envelope.metadata.get("message_type") == "unsupported"
    ):
        return
    registry = getattr(coordinator, "channel_registry", None)
    adapter = registry.get("whatsapp") if registry is not None else None
    if adapter is None:
        return
    operations = []
    typing_indicator = getattr(adapter, "send_typing_indicator", None)
    reaction_sender = getattr(adapter, "send_reaction", None)
    if typing and callable(typing_indicator):
        operations.append(typing_indicator(envelope.external_message_id))
    if reaction and callable(reaction_sender):
        operations.append(reaction_sender(envelope.sender, envelope.external_message_id))
    if operations:
        await asyncio.gather(*operations, return_exceptions=True)


async def receive(coordinator, envelope, provider, webhook_id, payload, thread_id):
    if provider == photo_inbox.SUMMARY_PROVIDER:
        raise ValueError("internal photo summaries cannot be received externally")
    if envelope.user_id is None:
        raise ValueError("inbox requires a resolved owner")
    source_key = hashlib.sha256(
        json.dumps(
            [
                provider,
                envelope.provider,
                envelope.channel.value,
                envelope.external_message_id,
            ]
        ).encode()
    ).hexdigest()
    async with coordinator._unit_of_work() as uow:
        await photo_inbox._lock(
            uow.session, f"source:{envelope.tenant_id}:{envelope.user_id}:{source_key}"
        )
        receipt, inserted = await uow.repo.record_webhook_event(
            envelope.tenant_id,
            provider=provider,
            webhook_id=webhook_id,
            event_type="inbox",
            payload=payload,
        )
        previous = await uow.session.scalar(
            select(InboundWork)
            .where(
                InboundWork.tenant_id == envelope.tenant_id,
                or_(
                    InboundWork.id == receipt.work_id,
                    and_(
                        InboundWork.provider == provider,
                        InboundWork.webhook_id == webhook_id,
                    ),
                ),
            )
            .with_for_update()
        )
        if previous is not None:
            if previous.user_id != envelope.user_id:
                raise ValueError("webhook belongs to another owner")
            receipt.work_id = previous.id
            _set_receipt(receipt, previous)
            return {"status": previous.status, "work_id": str(previous.id)}
        if not inserted:
            # No safe reconstruction of whether a pre-migration receipt already mutated state.
            return {"status": "review", "reason": "legacy_receipt_without_work"}
        previous = await uow.session.scalar(
            select(InboundWork)
            .where(
                InboundWork.tenant_id == envelope.tenant_id,
                InboundWork.user_id == envelope.user_id,
                InboundWork.source_key == source_key,
            )
            .with_for_update()
        )
        if previous is not None:
            receipt.work_id = previous.id
            _set_receipt(receipt, previous)
            return {"status": previous.status, "work_id": str(previous.id)}
        work = InboundWork(
            id=uuid4(),
            tenant_id=envelope.tenant_id,
            user_id=envelope.user_id,
            provider=provider,
            webhook_id=webhook_id,
            source_key=source_key,
            envelope=envelope.model_dump(mode="json"),
            thread_id=thread_id,
            status="pending",
            stage="received",
            attempts=0,
            available_at=datetime.now(UTC),
            result={},
        )
        uow.session.add(work)
        await uow.session.flush()
        receipt.work_id = work.id
        from .vision_board_inbox import (
            image_intent,
            pending_trip_card_id,
            single_trip_card_photo,
            trip_card_declined,
            trip_card_intent,
            trip_photo_declined,
        )

        if (
            envelope.attachments
            and envelope.channel is Channel.WHATSAPP
            and trip_photo_declined(envelope.text, has_attachment=True)
        ):
            work.result = {"photo_use_declined": True}
        elif (
            envelope.attachments
            and envelope.channel is Channel.WHATSAPP
            and trip_card_intent(envelope.text)
            and single_trip_card_photo(envelope)
        ):
            work.result = {"trip_card": True}
        elif envelope.attachments and image_intent(envelope.text):
            work.result = {"vision_board": True}
        elif (
            envelope.attachments
            and envelope.channel is Channel.WHATSAPP
            and not trip_card_declined(envelope.text)
        ):
            conversation = await uow.repo.find_conversation_by_thread(
                envelope.tenant_id,
                owner_user_id=envelope.user_id,
                provider=envelope.provider,
                channel=envelope.channel,
                external_thread_id=envelope.external_thread_id,
            )
            trip_id = (
                pending_trip_card_id(conversation.metadata_json or {}) if conversation else None
            )
            if trip_id is not None and single_trip_card_photo(envelope):
                work.result = {
                    "trip_card": True,
                    "pending_trip_card_trip_id": str(trip_id),
                }
            else:
                await photo_inbox.join_batch(uow, work, envelope)
        elif envelope.attachments:
            await photo_inbox.join_batch(uow, work, envelope)
        receipt.processing_status = EventProcessingStatus.RECEIVED
        result = {"status": "queued", "work_id": str(work.id)}
    await _send_whatsapp_feedback(coordinator, envelope, reaction=True)
    await _send_whatsapp_feedback(coordinator, envelope, typing=True)
    return result


def _set_receipt(receipt, work):
    if work.status not in {"pending", "running"}:
        receipt.processing_status = (
            EventProcessingStatus.PROCESSED
            if work.status == "completed"
            else EventProcessingStatus.FAILED
        )
        receipt.processed_at = receipt.processed_at or datetime.now(UTC)
        receipt.error = work.error_code


async def _finish_receipt(uow, work):
    if work.provider in {EVENT_PROVIDER, APPROVAL_PROVIDER} and work.result.get("event_id"):
        event = await uow.session.scalar(
            select(ExternalEvent).where(
                ExternalEvent.tenant_id == work.tenant_id,
                ExternalEvent.user_id == work.user_id,
                ExternalEvent.id == UUID(work.result["event_id"]),
            )
        )
        if event is not None:
            event.error = work.error_code or work.result.get("graph_error_code") or event.error
            event.processing_status = (
                EventProcessingStatus.FAILED
                if event.error
                else EventProcessingStatus.PROCESSING
                if work.result.get("approval_ids")
                and event.processing_status != EventProcessingStatus.PROCESSED
                else EventProcessingStatus.PROCESSED
            )
            event.processed_at = (
                None
                if event.processing_status == EventProcessingStatus.PROCESSING
                else datetime.now(UTC)
            )
    receipts = await uow.session.scalars(
        select(WebhookEvent).where(
            WebhookEvent.tenant_id == work.tenant_id,
            or_(
                WebhookEvent.work_id == work.id,
                and_(
                    WebhookEvent.provider == work.provider,
                    WebhookEvent.webhook_id == work.webhook_id,
                ),
            ),
        )
    )
    for receipt in receipts:
        _set_receipt(receipt, work)


async def _interrupted(uow, work):
    envelope = IncomingEnvelope.model_validate(work.envelope)
    if envelope.attachments and work.result.get("trip_card"):
        work.status, work.error_code = "failed", "TRIP_CARD_FAILED"
        delivery, _ = await enqueue(
            uow.repo,
            envelope.provider,
            OutboundMessage(
                tenant_id=work.tenant_id,
                channel=envelope.channel,
                recipient=envelope.sender,
                text=(
                    "I couldn't create that trip photo card. Please resend one photo with "
                    "‘make a trip card’."
                ),
            ),
            key=f"response:{envelope.metadata.get('request_id') or envelope.external_message_id}",
            user_id=work.user_id,
        )
        work.result = {**work.result, "delivery_id": str(delivery.id)}
        await _finish_receipt(uow, work)
        return
    if envelope.attachments and work.result.get("vision_board"):
        work.status, work.error_code = "failed", "VISION_BOARD_IMAGE_FAILED"
        delivery, _ = await enqueue(
            uow.repo,
            envelope.provider,
            OutboundMessage(
                tenant_id=work.tenant_id,
                channel=envelope.channel,
                recipient=envelope.sender,
                text=(
                    "I saved the image message, but couldn't infer the inspiration. "
                    "Please send it again with the destination or board name."
                ),
            ),
            key=f"response:{envelope.metadata.get('request_id') or envelope.external_message_id}",
            user_id=work.user_id,
        )
        work.result = {**work.result, "delivery_id": str(delivery.id)}
        await _finish_receipt(uow, work)
        return
    if envelope.attachments:
        work.status, work.error_code = "failed", "PHOTO_PROCESSING_FAILED"
        await _finish_receipt(uow, work)
        return  # The batch summary accounts for failed photos, without one reply per image.
    if work.provider == photo_inbox.SUMMARY_PROVIDER:
        work.status, work.error_code = "failed", "PHOTO_SUMMARY_FAILED"
        reply = (
            "I received your photo messages, but couldn't prepare their summary. "
            "Ask me to show your itinerary to check the saved flight details."
        )
    elif work.stage == "received":
        work.status, work.error_code = "failed", "INBOX_PREPARATION_FAILED"
        reply = "I saved your message, but couldn't start processing it. Please send it again."
    else:
        work.status, work.error_code = "review", "INBOX_ACTION_INTERRUPTED"
        reply = (
            "I saved your message, but processing was interrupted. "
            "Please check your itinerary before repeating a change, "
            "or ask me to show your plan."
        )
    delivery, _ = await enqueue(
        uow.repo,
        envelope.provider,
        OutboundMessage(
            tenant_id=work.tenant_id,
            channel=envelope.channel,
            recipient=envelope.sender,
            text=reply,
        ),
        key=f"response:{envelope.metadata.get('request_id') or envelope.external_message_id}",
        user_id=work.user_id,
    )
    work.result = {**work.result, "delivery_id": str(delivery.id)}
    await photo_inbox.complete_batch(uow.session, work)
    await _finish_receipt(uow, work)


async def process(runtime, tenant_id: UUID, work_id: UUID, *, evaluation_inline: bool = False):
    factory = runtime.coordinator.session_factory
    async with UnitOfWork(factory) as uow:
        # Serialize claims per owner, without keeping a lock across network/model work.
        owner = await uow.session.scalar(
            select(InboundWork.user_id).where(
                InboundWork.tenant_id == tenant_id,
                InboundWork.id == work_id,
            )
        )
        if owner is None:
            return "not_found"
        lock = int.from_bytes(
            hashlib.sha256(f"inbox:{tenant_id}:{owner}".encode()).digest()[:8], signed=True
        )
        acquired = await uow.session.scalar(
            text("SELECT pg_try_advisory_xact_lock(:key)"), {"key": lock}
        )
        if not acquired:
            return "running"
        work = await uow.session.scalar(
            select(InboundWork)
            .where(
                InboundWork.tenant_id == tenant_id,
                InboundWork.id == work_id,
            )
            .with_for_update(skip_locked=True)
        )
        if work is None:
            return "running"
        if work.status not in {"pending", "running"}:
            return work.status
        if (
            work.envelope.get("metadata", {}).get("evaluation_inline") is True
            and not evaluation_inline
        ):
            # Only the evaluator may execute this work: its process owns the paid-call reservation.
            return "evaluation_owned"
        now = datetime.now(UTC)
        resumable = (
            bool(work.result.get("assignment"))
            or bool(work.envelope.get("attachments"))
            or work.provider
            in {
                photo_inbox.SUMMARY_PROVIDER,
                APPROVAL_PROVIDER,
            }
        )
        if work.status == "running":
            if work.lease_expires_at > now:
                return "running"
            if (
                work.stage == "reply_queued"
                or work.result.get("media_done")
                or work.result.get("ignored")
            ):
                work.status = "completed"
                await _finish_receipt(uow, work)
                return work.status
            if work.stage == "acting" and not resumable:
                # ponytail: uncheckpointed mutations need command-level idempotency before replay.
                await _interrupted(uow, work)
                return work.status
        first = await uow.session.scalar(
            select(InboundWork.id)
            .where(
                InboundWork.tenant_id == tenant_id,
                InboundWork.user_id == owner,
                InboundWork.status.in_(("pending", "running")),
            )
            .order_by(InboundWork.created_at, InboundWork.id)
            .limit(1)
        )
        if first != work.id or work.available_at > now:
            return "pending"
        if work.attempts >= 3:
            await _interrupted(uow, work)
            return work.status
        work.status, work.claim_token = "running", uuid4()
        work.error_code = None
        work.attempts += 1
        work.lease_expires_at = now + timedelta(seconds=120)
        scope = (tenant_id, work.user_id, work.id, work.claim_token)
        envelope = IncomingEnvelope.model_validate(work.envelope)
        thread_id = work.thread_id
        summary = work.provider == photo_inbox.SUMMARY_PROVIDER
        event_work = work.provider == EVENT_PROVIDER
        approval_work = work.provider == APPROVAL_PROVIDER
        pending_trip_card_trip_id = work.result.get("pending_trip_card_trip_id")
        if pending_trip_card_trip_id:
            envelope = envelope.model_copy(
                update={
                    "metadata": {
                        **envelope.metadata,
                        "pending_trip_card_trip_id": pending_trip_card_trip_id,
                    }
                }
            )
    context_token = active_inbox.set(scope)
    try:
        async with asyncio.timeout(90):
            message = None
            if event_work:
                message, _ = await runtime.coordinator.persist_event(
                    EventEnvelope.model_validate(envelope.metadata["event"]),
                    thread_id=thread_id,
                )
            elif not summary and not approval_work:
                message, _ = await runtime.coordinator.persist_message(
                    envelope, thread_id=thread_id
                )
            async with runtime.coordinator._unit_of_work() as uow:
                work = await check_inbox_claim(uow.session)
                work.stage = "acting"
                if approval_work and envelope.metadata.get("event_id"):
                    work.result = {**work.result, "event_id": envelope.metadata["event_id"]}
            if summary:
                await photo_inbox.summarize(runtime, envelope)
            else:
                if approval_work:
                    from .approval_inbox import process as process_approval

                    result = await process_approval(runtime, envelope)
                else:
                    result = (
                        await runtime._process_inbox_event(envelope, message)
                        if event_work
                        else await runtime._process_inbox_message(envelope, message)
                    )
                    if isinstance(result, dict) and result.get("status") == "ignored":
                        async with runtime.coordinator._unit_of_work() as ignored_uow:
                            work = await check_inbox_claim(ignored_uow.session)
                            work.result = {
                                **work.result,
                                "ignored": result.get("reason") or "ignored",
                            }
                if envelope.provider == "private-api" and isinstance(result, dict):
                    from .private_intake import graph_outcome

                    await graph_outcome(runtime, envelope, result)
    except InboxLeaseLost:
        return "lease_lost"
    except Exception:
        pass  # Recovery below uses the last committed stage, never exception text.
    finally:
        active_inbox.reset(context_token)
    async with UnitOfWork(factory) as uow:
        work = await uow.session.scalar(
            select(InboundWork)
            .where(
                InboundWork.tenant_id == tenant_id,
                InboundWork.id == work_id,
            )
            .with_for_update()
        )
        if work.status != "running" or work.claim_token != scope[3]:
            return "lease_lost"
        resumable = resumable or bool(work.result.get("assignment"))
        if (
            work.stage == "reply_queued"
            or work.result.get("media_done")
            or work.result.get("ignored")
        ):
            work.status = "completed"
            await _finish_receipt(uow, work)
        elif (work.stage == "acting" and not resumable) or work.attempts >= 3:
            await _interrupted(uow, work)
        else:
            work.status, work.error_code = "pending", "INBOX_PREPARATION_FAILED"
            work.available_at = datetime.now(UTC) + timedelta(seconds=2**work.attempts)
        status = work.status
    return status


async def drain_once(runtime, tenant_id: UUID, limit=50):
    if not 1 <= limit <= 100:
        raise ValueError("inbox limit must be 1–100")
    await photo_inbox.schedule(runtime, tenant_id)
    async with UnitOfWork(runtime.coordinator.session_factory) as uow:
        older = aliased(InboundWork)
        predecessor = exists(
            select(older.id).where(
                older.tenant_id == tenant_id,
                older.user_id == InboundWork.user_id,
                older.status.in_(("pending", "running")),
                or_(
                    older.created_at < InboundWork.created_at,
                    and_(older.created_at == InboundWork.created_at, older.id < InboundWork.id),
                ),
            )
        )
        ids = list(
            await uow.session.scalars(
                select(InboundWork.id)
                .where(
                    InboundWork.tenant_id == tenant_id,
                    InboundWork.status.in_(("pending", "running")),
                    InboundWork.available_at <= datetime.now(UTC),
                    func.coalesce(
                        InboundWork.envelope["metadata"]["evaluation_inline"].as_boolean(), False
                    ).is_(False),
                    or_(
                        InboundWork.status == "pending",
                        InboundWork.lease_expires_at <= datetime.now(UTC),
                    ),
                    ~predecessor,
                )
                .order_by(InboundWork.created_at, InboundWork.id)
                .limit(limit)
            )
        )
    counts = {}
    for work_id in ids:
        result = await process(runtime, tenant_id, work_id)
        counts[result] = counts.get(result, 0) + 1
    return counts
