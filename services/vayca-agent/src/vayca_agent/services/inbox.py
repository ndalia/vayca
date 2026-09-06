"""Durable webhook work, owner ordering, and fenced recovery."""

import asyncio
import hashlib
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from sqlalchemy import and_, exists, or_, select, text
from sqlalchemy.orm import aliased

from vayca_agent.db.models import InboundWork
from vayca_agent.db.session import InboxLeaseLost, UnitOfWork, active_inbox, check_inbox_claim
from vayca_agent.domain.enums import EventProcessingStatus
from vayca_agent.domain.messages import IncomingEnvelope, OutboundMessage

from . import photo_inbox
from .outbox import enqueue


async def receive(coordinator, envelope, provider, webhook_id, payload, thread_id):
    if provider == photo_inbox.SUMMARY_PROVIDER:
        raise ValueError("internal photo summaries cannot be received externally")
    if envelope.user_id is None:
        raise ValueError("inbox requires a resolved owner")
    async with coordinator._unit_of_work() as uow:
        receipt, inserted = await uow.repo.record_webhook_event(
            envelope.tenant_id,
            provider=provider,
            webhook_id=webhook_id,
            event_type="inbox",
            payload=payload,
        )
        previous = await uow.session.scalar(
            select(InboundWork).where(
                InboundWork.tenant_id == envelope.tenant_id,
                InboundWork.provider == provider,
                InboundWork.webhook_id == webhook_id,
            )
        )
        if previous is not None:
            if previous.user_id != envelope.user_id:
                raise ValueError("webhook belongs to another owner")
            return {"status": previous.status, "work_id": str(previous.id)}
        if not inserted:
            # No safe reconstruction of whether a pre-migration receipt already mutated state.
            return {"status": "review", "reason": "legacy_receipt_without_work"}
        work = InboundWork(
            id=uuid4(),
            tenant_id=envelope.tenant_id,
            user_id=envelope.user_id,
            provider=provider,
            webhook_id=webhook_id,
            envelope=envelope.model_dump(mode="json"),
            thread_id=thread_id,
            status="pending",
            stage="received",
            attempts=0,
            available_at=datetime.now(UTC),
            result={},
        )
        uow.session.add(work)
        if envelope.attachments:
            await photo_inbox.join_batch(uow, work, envelope)
        receipt.processing_status = EventProcessingStatus.RECEIVED
        return {"status": "queued", "work_id": str(work.id)}


async def _finish_receipt(uow, work):
    receipt = await uow.repo.get_webhook_event(
        work.tenant_id,
        provider=work.provider,
        webhook_id=work.webhook_id,
    )
    if receipt is not None:
        receipt.processing_status = (
            EventProcessingStatus.PROCESSED
            if work.status == "completed"
            else EventProcessingStatus.FAILED
        )
        receipt.processed_at = datetime.now(UTC)
        receipt.error = work.error_code


async def _interrupted(uow, work):
    envelope = IncomingEnvelope.model_validate(work.envelope)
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
    await enqueue(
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
    await photo_inbox.complete_batch(uow.session, work)
    await _finish_receipt(uow, work)


async def process(runtime, tenant_id: UUID, work_id: UUID):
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
        now = datetime.now(UTC)
        resumable = (
            bool(work.envelope.get("attachments")) or work.provider == photo_inbox.SUMMARY_PROVIDER
        )
        if work.status == "running":
            if work.lease_expires_at > now:
                return "running"
            if work.stage == "reply_queued" or work.result.get("media_done"):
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
    context_token = active_inbox.set(scope)
    try:
        async with asyncio.timeout(90):
            message = None
            if not summary:
                message, _ = await runtime.coordinator.persist_message(
                    envelope, thread_id=thread_id
                )
            async with runtime.coordinator._unit_of_work() as uow:
                work = await check_inbox_claim(uow.session)
                work.stage = "acting"
            if summary:
                await photo_inbox.summarize(runtime, envelope)
            else:
                await runtime._process_inbox_message(envelope, message)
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
        if work.stage == "reply_queued" or work.result.get("media_done"):
            work.status = "completed"
            await _finish_receipt(uow, work)
        elif (work.stage == "acting" and not resumable) or work.attempts >= 3:
            await _interrupted(uow, work)
        else:
            work.status, work.error_code = "pending", "INBOX_PREPARATION_FAILED"
            work.available_at = datetime.now(UTC) + timedelta(seconds=2**work.attempts)
        return work.status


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
