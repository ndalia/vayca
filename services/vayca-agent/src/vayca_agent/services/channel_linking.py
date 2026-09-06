"""Phone-bound, single-use linking; never transfers an existing identity."""

import hashlib
import hmac
import re
import secrets
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from sqlalchemy import select, text

from vayca_agent.db.models import ChannelIdentity, ChannelLinkChallenge
from vayca_agent.db.repositories import NotFoundError
from vayca_agent.domain.enums import Channel, EventProcessingStatus
from vayca_agent.domain.messages import OutboundMessage

from .outbox import enqueue

COMMAND = "vayca-link"
INVALID = "That linking code is invalid or expired. Request a new code from your account."
CONFLICT = "This number already has a Vayca account. No accounts or trips were moved."


def phone_number(value: str) -> str:
    if not re.fullmatch(r"\+?[1-9][0-9]{6,14}", value):
        raise ValueError("Use an international phone number: 7–15 digits, optional leading +")
    return value.removeprefix("+")


def is_link_command(value: str) -> bool:
    return bool(value.split()) and value.split()[0].casefold() == COMMAND


def redact_link_codes(value):
    if isinstance(value, dict):
        return {key: redact_link_codes(item) for key, item in value.items()}
    if isinstance(value, list):
        return [redact_link_codes(item) for item in value]
    if isinstance(value, str) and is_link_command(value):
        return "[redacted linking code]"
    return value


async def phone_identities(session, tenant_id: UUID, phone: str):
    # Serialize linking and first-message registration, including legacy '+' aliases.
    key = int.from_bytes(
        hashlib.sha256(f"whatsapp:{tenant_id}:{phone}".encode()).digest()[:8],
        signed=True,
    )
    await session.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": key})
    return list(
        await session.scalars(
            select(ChannelIdentity).where(
                ChannelIdentity.tenant_id == tenant_id,
                ChannelIdentity.provider == "whatsapp",
                ChannelIdentity.channel == Channel.WHATSAPP,
                ChannelIdentity.external_identity.in_((phone, "+" + phone)),
            )
        )
    )


async def issue_challenge(coordinator, tenant_id: UUID, user_id: UUID, expected_phone: str):
    phone = phone_number(expected_phone)
    token = secrets.token_urlsafe(32)
    challenge = ChannelLinkChallenge(
        id=uuid4(),
        tenant_id=tenant_id,
        user_id=user_id,
        expected_phone=phone,
        token_hash=hashlib.sha256(token.encode()).hexdigest(),
        expires_at=datetime.now(UTC) + timedelta(minutes=10),
    )
    async with coordinator._unit_of_work() as uow:
        if await uow.repo.get_user(tenant_id, user_id) is None:
            raise NotFoundError("user not found")
        uow.session.add(challenge)
    return {
        "challenge_id": str(challenge.id),
        "expires_at": challenge.expires_at.isoformat(),
        "message": f"{COMMAND} {challenge.id} {token}",
    }


async def redeem_challenge(coordinator, envelope, webhook_id: str):
    """Called only from the signed WhatsApp path; no raw token reaches persistence."""
    try:
        phone = phone_number(envelope.sender)
        command, challenge_id, token = envelope.text.split()
        challenge_id = UUID(challenge_id)
        if (
            command.casefold() != COMMAND
            or envelope.attachments
            or envelope.metadata.get("message_type", "text") != "text"
            or not re.fullmatch(r"[A-Za-z0-9_-]{43}", token)
        ):
            raise ValueError
    except ValueError:
        phone, challenge_id, token = None, None, ""
    async with coordinator._unit_of_work() as uow:
        receipt, inserted = await uow.repo.record_webhook_event(
            envelope.tenant_id,
            provider="whatsapp",
            webhook_id=webhook_id,
            event_type="channel_link",
            payload={"kind": "channel_link", "text": "[redacted]"},
        )
        if not inserted:
            return {
                "status": "duplicate",
                "webhook_id": webhook_id,
                "delivery_id": receipt.payload.get("delivery_id"),
            }
        reply = INVALID
        linked_user = None
        challenge = None
        if challenge_id is not None:
            challenge = await uow.session.scalar(
                select(ChannelLinkChallenge)
                .where(
                    ChannelLinkChallenge.id == challenge_id,
                    ChannelLinkChallenge.tenant_id == envelope.tenant_id,
                )
                .with_for_update()
            )
        identities = []
        if challenge is not None and challenge.expected_phone == phone:
            identities = await phone_identities(uow.session, envelope.tenant_id, phone)
        # Check server expiry after acquiring both locks, not before a potentially long wait.
        if (
            challenge is not None
            and challenge.consumed_at is None
            and challenge.expires_at > datetime.now(UTC)
            and challenge.expected_phone == phone
            and hmac.compare_digest(
                challenge.token_hash, hashlib.sha256(token.encode()).hexdigest()
            )
        ):
            if len(identities) > 1 or any(i.user_id != challenge.user_id for i in identities):
                reply = CONFLICT
            else:
                identity = identities[0] if identities else None
                if identity is None:
                    identity, _ = await uow.repo.get_or_create_channel_identity(
                        envelope.tenant_id,
                        provider="whatsapp",
                        channel=Channel.WHATSAPP,
                        external_identity=phone,
                        user_id=challenge.user_id,
                    )
                if identity.user_id != challenge.user_id:
                    reply = CONFLICT
                else:
                    linked_user = challenge.user_id
                    reply = (
                        "Your WhatsApp is linked to your Vayca account. "
                        "You can ask about your trips."
                    )
            # A verified attempt consumes the code even when a conflicting binding exists.
            challenge.consumed_at = datetime.now(UTC)
        receipt.processing_status = EventProcessingStatus.PROCESSED
        receipt.processed_at = datetime.now(UTC)
        delivery, _ = await enqueue(
            uow.repo,
            "whatsapp",
            OutboundMessage(
                tenant_id=envelope.tenant_id,
                channel=Channel.WHATSAPP,
                recipient=envelope.sender,
                text=reply,
            ),
            key=f"link:{webhook_id}",
            user_id=linked_user,
        )
        receipt.payload = {**receipt.payload, "delivery_id": str(delivery.id)}
    return {
        "status": "completed",
        "response_text": reply,
        "webhook_id": webhook_id,
        "delivery_id": str(delivery.id),
    }
