"""Postgres reply intents, bounded safe retries, and explicit uncertain delivery."""

import asyncio
import hashlib
import json
import re
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import httpx
from sqlalchemy import and_, or_, select, text

from vayca_agent.db.models import Conversation, OutboundDelivery, Trip, WebhookEvent
from vayca_agent.db.repositories import TenantScopeError
from vayca_agent.db.session import UnitOfWork, active_inbox, check_inbox_claim
from vayca_agent.domain.enums import Channel, EventProcessingStatus
from vayca_agent.domain.messages import OutboundMessage

from .photo_inbox import complete_batch
from .private_intake import PROVIDER as PRIVATE_PROVIDER
from .private_intake import private_work

MAX_ATTEMPTS = 5


def delivery_key(user_id, channel, recipient, key):
    return hashlib.sha256(
        json.dumps([str(user_id), channel.value, recipient, key]).encode()
    ).hexdigest()


async def enqueue(repo, provider: str, message: OutboundMessage, *, key: str, user_id=None):
    """Use the caller's transaction when a reply accompanies a canonical mutation."""
    if not key:
        raise ValueError("delivery requires a stable source key")
    work = await check_inbox_claim(repo.session)
    if work is not None and (work.tenant_id != message.tenant_id or work.user_id != user_id):
        raise ValueError("reply intent is outside the active inbox owner scope")
    if private_work(work):
        provider = PRIVATE_PROVIDER
        message = message.model_copy(update={"channel": Channel.APP, "recipient": str(user_id)})
    if provider == PRIVATE_PROVIDER and (
        not user_id
        or message.channel is not Channel.APP
        or message.recipient != str(user_id)
        or (work is not None and not private_work(work))
    ):
        raise ValueError("private replies must address their authenticated owner")
    selection = work.result.get("trip_selection") if work is not None else None
    if selection and work.stage != "reply_queued":
        # Read locked columns, not a possibly dirty ORM snapshot from reply construction.
        current = (
            await repo.session.execute(
                select(Conversation.id, Conversation.metadata_json)
                .where(
                    Conversation.id == UUID(selection["conversation_id"]),
                    Conversation.tenant_id == work.tenant_id,
                    Conversation.owner_user_id == work.user_id,
                )
                .with_for_update()
            )
        ).one_or_none()
        owned = await repo.session.scalar(
            select(Trip.id)
            .where(
                Trip.id == UUID(selection["trip_id"]),
                Trip.tenant_id == work.tenant_id,
                Trip.owner_user_id == work.user_id,
            )
            .with_for_update()
        )
        if (
            current is None
            or owned is None
            or current.metadata_json.get("active_trip_id") != selection["previous_trip_id"]
        ):
            raise TenantScopeError("trip selection changed before its reply could commit")
        conversation = await repo.session.get(Conversation, current.id)
        conversation.metadata_json = {
            **conversation.metadata_json,
            "active_trip_id": selection["trip_id"],
        }
    dedupe = delivery_key(user_id, message.channel, message.recipient, key)
    now = datetime.now(UTC)
    delivery, inserted = await repo._insert_idempotent(
        OutboundDelivery,
        {
            "id": uuid4(),
            "tenant_id": message.tenant_id,
            "user_id": user_id,
            "provider": provider,
            "dedupe_key": dedupe,
            "message": message.model_dump(mode="json"),
            "status": "accepted" if provider == PRIVATE_PROVIDER else "pending",
            "attempts": 0,
            "available_at": now,
            "expires_at": now + timedelta(hours=23),
        },
        ("tenant_id", "provider", "dedupe_key"),
    )
    if work is not None:
        work.stage = "reply_queued"
        result = dict(work.result)
        result.setdefault("delivery_id", str(delivery.id))
        work.result = result
        error = delivery.message.get("metadata", {}).get("error_code")
        if isinstance(error, str) and re.fullmatch(r"[a-z_]{1,100}", error):
            work.result = {**work.result, "graph_error_code": error}
        await complete_batch(repo.session, work)
    return delivery, inserted


async def queue_reply(
    coordinator,
    repo,
    envelope,
    reply,
    *,
    choices=None,
    flow=None,
    attachments=None,
    follow_up=None,
):
    """Commit a command's acknowledgement in the same transaction as its state."""
    if active_inbox.get() is not None:
        payload = envelope.metadata
        provider = str(payload.get("channel_adapter") or envelope.provider)
        if coordinator.channel_registry.get(provider) is None:
            provider = "console" if coordinator.channel_registry.get("console") else provider
        key = f"response:{payload.get('request_id') or envelope.external_message_id}"
        attachments = list(attachments or ())

        async def queue_message(
            text,
            message_choices,
            suffix="",
            message_attachments=None,
            requires_delivery_id=None,
        ):
            message_attachments = list(message_attachments or ())
            interactive = (
                (message_choices or flow)
                and len(text) <= 1024
                and (envelope.channel is Channel.WHATSAPP or envelope.provider == PRIVATE_PROVIDER)
                and not message_attachments
            )
            body, cta = text, None
            if (
                not message_attachments
                and not interactive
                and (envelope.channel is Channel.WHATSAPP or envelope.provider == PRIVATE_PROVIDER)
            ):
                from .plan_conversation import itinerary_button

                body, cta = itinerary_button(text, coordinator.itinerary_base_url)
            message_key = key + suffix
            delivery, _ = await enqueue(
                repo,
                provider,
                OutboundMessage(
                    tenant_id=envelope.tenant_id,
                    channel=envelope.channel,
                    recipient=str(
                        payload.get("recipient") or payload.get("sender") or envelope.sender
                    ),
                    thread_id=payload.get("thread_id") or envelope.external_thread_id,
                    reply_to_id=payload.get("reply_to_id"),
                    text=body,
                    attachments=message_attachments,
                    metadata={
                        "idempotency_key": message_key,
                        **(
                            {"agent_run_id": payload["agent_run_id"]}
                            if payload.get("agent_run_id")
                            else {}
                        ),
                        **({"whatsapp_choices": message_choices} if interactive else {}),
                        **({"whatsapp_cta": cta} if cta else {}),
                        **({"whatsapp_flow": flow} if flow and not message_attachments else {}),
                        **(
                            {"requires_delivery_id": str(requires_delivery_id)}
                            if requires_delivery_id
                            else {}
                        ),
                    },
                ),
                key=message_key,
                user_id=envelope.user_id,
            )
            return delivery

        primary = await queue_message(reply, choices, message_attachments=attachments)
        if follow_up is not None:
            follow_text, follow_choices = (
                follow_up if isinstance(follow_up, tuple) else (follow_up, None)
            )
            await queue_message(
                follow_text,
                follow_choices,
                suffix=":follow-up",
                requires_delivery_id=primary.id if primary is not None else None,
            )
    return reply


async def dispatch(factory, registry, tenant_id: UUID, delivery_id: UUID) -> str:
    """Lease before sending; a lost/expired sending lease is uncertain, never retried."""
    from .flight_alerts import flight_delivery_error, lock_delivery_subscription

    claim = uuid4()
    async with UnitOfWork(factory) as uow:
        subscription = await lock_delivery_subscription(uow.repo, tenant_id, delivery_id)
        row = await uow.session.scalar(
            select(OutboundDelivery)
            .where(OutboundDelivery.tenant_id == tenant_id, OutboundDelivery.id == delivery_id)
            .with_for_update()
        )
        if row is None:
            return "not_found"
        now = datetime.now(UTC)
        if row.status == "sending":
            if row.lease_expires_at <= now:
                row.status, row.last_error_code = "unknown", "WORKER_LOST_DURING_SEND"
            return row.status
        if row.status not in {"pending", "retry"}:
            return row.status
        if row.expires_at <= now:
            row.status, row.last_error_code = "expired", "REPLY_EXPIRED"
            return row.status
        if row.available_at > now:
            return row.status
        dependency_id = row.message.get("metadata", {}).get("requires_delivery_id")
        if dependency_id:
            try:
                parent_id = UUID(str(dependency_id))
            except ValueError:
                row.status, row.last_error_code = "failed", "DELIVERY_DEPENDENCY_NOT_FOUND"
                return row.status
            parent = await uow.session.scalar(
                select(OutboundDelivery)
                .where(
                    OutboundDelivery.tenant_id == tenant_id,
                    OutboundDelivery.id == parent_id,
                )
                .with_for_update()
            )
            if parent is None:
                row.status, row.last_error_code = "failed", "DELIVERY_DEPENDENCY_NOT_FOUND"
                return row.status
            if (
                parent.id == row.id
                or parent.user_id != row.user_id
                or parent.provider != row.provider
                or parent.message.get("channel") != row.message.get("channel")
                or parent.message.get("recipient") != row.message.get("recipient")
            ):
                row.status, row.last_error_code = "failed", "DELIVERY_DEPENDENCY_NOT_ACCEPTED"
                return row.status
            if parent.status not in {"accepted", "delivered", "read"}:
                if parent.status in {"pending", "retry", "sending"}:
                    row.available_at = max(now + timedelta(seconds=2), parent.available_at)
                    return "waiting"
                row.status, row.last_error_code = "failed", "DELIVERY_DEPENDENCY_NOT_ACCEPTED"
                return row.status
        rejection = await flight_delivery_error(uow.repo, row, subscription)
        if rejection:
            row.status, row.last_error_code = "failed", rejection
            return row.status
        now = datetime.now(UTC)
        if row.expires_at <= now:
            row.status, row.last_error_code = "expired", "REPLY_EXPIRED"
            return row.status
        row.status = "sending"
        row.attempts += 1
        row.claim_token = claim
        row.lease_expires_at = now + timedelta(seconds=60)
        raw_message, provider = row.message, row.provider
    # No database transaction is held over network I/O.
    external_id, error = None, None
    send_started = False
    try:
        message = OutboundMessage.model_validate(raw_message)
        if message.tenant_id != tenant_id:
            raise ValueError("outbox tenant mismatch")
        message = message.model_copy(
            update={
                "metadata": {
                    **message.metadata,
                    "idempotency_key": f"delivery:{delivery_id}",
                }
            }
        )
        registry.require(provider)
        send_started = True
        async with asyncio.timeout(30):
            result = await registry.send(provider, message)
        outcome = "accepted" if result.accepted else "failed"
        external_id = result.external_message_id
        error = None if result.accepted else "PROVIDER_REJECTED"
    except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout):
        outcome, error = "retry", "CONNECT_FAILED"
    except httpx.HTTPStatusError as exc:
        code = exc.response.status_code
        outcome = (
            "retry" if code == 429 else "failed" if 400 <= code < 500 and code != 408 else "unknown"
        )
        error = f"HTTP_{code}"
    except (ValueError, KeyError):
        outcome, error = (
            ("unknown", "SEND_OUTCOME_UNKNOWN")
            if send_started
            else ("failed", "INVALID_DELIVERY_CONFIGURATION")
        )
    except Exception:
        # Includes read/write timeouts: acceptance cannot be disproved after bytes were sent.
        outcome, error = "unknown", "SEND_OUTCOME_UNKNOWN"
    async with UnitOfWork(factory) as uow:
        if provider == "whatsapp" and external_id:
            await _status_lock(uow.session, tenant_id, external_id)
        row = await uow.session.scalar(
            select(OutboundDelivery)
            .where(OutboundDelivery.tenant_id == tenant_id, OutboundDelivery.id == delivery_id)
            .with_for_update()
        )
        if row.claim_token != claim or row.status not in {"sending", "unknown"}:
            return row.status
        row.status = "failed" if outcome == "retry" and row.attempts >= MAX_ATTEMPTS else outcome
        row.last_error_code = (
            "RETRY_EXHAUSTED" if row.status == "failed" and outcome == "retry" else error
        )
        row.external_message_id = external_id
        row.lease_expires_at = None
        row.available_at = datetime.now(UTC) + timedelta(seconds=min(300, 2**row.attempts))
        if provider == "whatsapp" and external_id:
            prefix = _status_key(external_id, message.recipient.removeprefix("+"))
            observations = await uow.session.scalars(
                select(WebhookEvent).where(
                    WebhookEvent.tenant_id == tenant_id,
                    WebhookEvent.provider == "whatsapp-status",
                    WebhookEvent.webhook_id.in_(
                        f"{prefix}:{s}" for s in ("sent", "delivered", "read", "failed")
                    ),
                )
            )
            for observation in observations:
                _apply_status(row, observation.payload["status"])
        return row.status


async def drain_once(factory, registry, tenant_id: UUID, limit: int = 50) -> dict[str, int]:
    if not 1 <= limit <= 100:
        raise ValueError("outbox limit must be 1–100")
    async with UnitOfWork(factory) as uow:
        ids = list(
            await uow.session.scalars(
                select(OutboundDelivery.id)
                .where(
                    OutboundDelivery.tenant_id == tenant_id,
                    or_(
                        OutboundDelivery.status.in_(("pending", "retry")),
                        and_(
                            OutboundDelivery.status == "sending",
                            OutboundDelivery.lease_expires_at <= datetime.now(UTC),
                        ),
                    ),
                    OutboundDelivery.available_at <= datetime.now(UTC),
                )
                .order_by(OutboundDelivery.created_at)
                .limit(limit)
            )
        )
    counts: dict[str, int] = {}
    for delivery_id in ids:
        outcome = await dispatch(factory, registry, tenant_id, delivery_id)
        counts[outcome] = counts.get(outcome, 0) + 1
    return counts


async def record_whatsapp_status(
    factory, tenant_id: UUID, provider_message_id: str, recipient: str, status: str
) -> bool:
    """Caller verifies Meta signature and receiver; old status events cannot regress success."""
    if status not in {"sent", "delivered", "read", "failed"}:
        return False
    async with UnitOfWork(factory) as uow:
        await _status_lock(uow.session, tenant_id, provider_message_id)
        receipt, _ = await uow.repo.record_webhook_event(
            tenant_id,
            provider="whatsapp-status",
            webhook_id=f"{_status_key(provider_message_id, recipient)}:{status}",
            event_type="delivery_status",
            payload={"message_id": provider_message_id, "recipient": recipient, "status": status},
        )
        receipt.processing_status = EventProcessingStatus.PROCESSED
        receipt.processed_at = datetime.now(UTC)
        rows = list(
            await uow.session.scalars(
                select(OutboundDelivery)
                .where(
                    OutboundDelivery.tenant_id == tenant_id,
                    OutboundDelivery.provider == "whatsapp",
                    OutboundDelivery.external_message_id == provider_message_id,
                )
                .with_for_update()
            )
        )
        if len(rows) != 1 or rows[0].message.get("recipient", "").removeprefix("+") != recipient:
            return False
        _apply_status(rows[0], status)
        return True


def _status_key(message_id: str, recipient: str) -> str:
    return hashlib.sha256(f"{message_id}:{recipient}".encode()).hexdigest()


async def _status_lock(session, tenant_id, message_id):
    key = int.from_bytes(
        hashlib.sha256(f"status:{tenant_id}:{message_id}".encode()).digest()[:8], signed=True
    )
    await session.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": key})


def _apply_status(row, status):
    desired = "accepted" if status == "sent" else status
    rank = {"accepted": 0, "failed": 1, "delivered": 2, "read": 3}
    if rank[desired] > rank.get(row.status, -1):
        row.status = desired
        row.last_error_code = "PROVIDER_DELIVERY_FAILED" if desired == "failed" else None
