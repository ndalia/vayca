"""Resend email channel adapter and signed inbound webhook boundary."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import PurePosixPath
from typing import Any
from urllib.parse import urlparse
from uuid import UUID

import resend
from pydantic import SecretStr

from vayca_agent.domain.enums import Channel
from vayca_agent.domain.messages import (
    IncomingEnvelope,
    MessageAttachment,
    OutboundMessage,
    SendResult,
)


class ResendWebhookVerificationError(ValueError):
    """Raised when a Resend webhook cannot be verified with Svix headers."""


def _secret_value(value: str | SecretStr | None) -> str | None:
    if value is None:
        return None
    return value.get_secret_value() if isinstance(value, SecretStr) else value


def _header(headers: Mapping[str, str], name: str) -> str | None:
    wanted = name.casefold()
    for key, value in headers.items():
        if key.casefold() == wanted:
            return value
    return None


def resend_delivery_id(headers: Mapping[str, str]) -> str | None:
    """Return Svix's delivery id used for inbound idempotency."""

    return _header(headers, "svix-id")


def _timestamp(value: Any, fallback: datetime) -> datetime:
    if value is None:
        return fallback
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, (int, float)):
        parsed = datetime.fromtimestamp(value, tz=UTC)
    elif isinstance(value, str):
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    else:
        raise ValueError("Resend timestamp must be an ISO timestamp or epoch")
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError("Resend timestamp must include a timezone")
    return parsed.astimezone(UTC)


def _string(value: Any, *, field: str, required: bool = False) -> str | None:
    if value is None:
        if required:
            raise ValueError(f"Resend webhook missing {field}")
        return None
    if not isinstance(value, str):
        value = str(value)
    if required and not value.strip():
        raise ValueError(f"Resend webhook missing {field}")
    return value


def _response_id(response: Any) -> str | None:
    if isinstance(response, Mapping):
        value = response.get("id") or response.get("email_id")
    else:
        value = getattr(response, "id", None) or getattr(response, "email_id", None)
    return str(value) if value else None


def _attachment(value: Any, index: int) -> MessageAttachment:
    if not isinstance(value, Mapping):
        raise ValueError("Resend attachment must be an object")
    url = value.get("url") or value.get("download_url")
    filename = value.get("filename") or value.get("name")
    if not filename and isinstance(url, str):
        filename = PurePosixPath(urlparse(url).path).name
    attachment_id = value.get("id") or value.get("attachment_id")
    return MessageAttachment(
        filename=str(filename or f"attachment-{index + 1}"),
        content_type=str(
            value.get("content_type") or value.get("mime_type") or "application/octet-stream"
        ),
        storage_key=str(attachment_id) if attachment_id else None,
        url=str(url) if url else None,
        size_bytes=int(value["size_bytes"]) if value.get("size_bytes") is not None else None,
    )


def _addresses(value: Any) -> list[str]:
    if value is None:
        return []
    values: Sequence[Any] = value if isinstance(value, (list, tuple)) else [value]
    result: list[str] = []
    for item in values:
        if isinstance(item, Mapping):
            item = item.get("email") or item.get("address")
        if item:
            result.append(str(item))
    return result


def normalize_resend_inbound(
    payload: Mapping[str, Any],
    *,
    tenant_id: UUID,
    user_id: UUID | None = None,
    received_at: datetime | None = None,
    delivery_id: str | None = None,
) -> IncomingEnvelope:
    """Normalize an ``email.received`` event without pretending metadata is content."""

    event_type = payload.get("type") or payload.get("event")
    if event_type != "email.received":
        raise ValueError("unsupported Resend webhook event")
    data = payload.get("data")
    if not isinstance(data, Mapping):
        raise ValueError("Resend webhook data must be an object")

    email_id = _string(data.get("email_id") or data.get("id"), field="email_id", required=True)
    sender = _string(data.get("from") or data.get("sender"), field="from", required=True)
    assert email_id is not None
    assert sender is not None
    recipients = _addresses(data.get("to") or data.get("recipients"))
    timestamp = _timestamp(
        data.get("created_at") or payload.get("created_at") or payload.get("timestamp"),
        received_at or datetime.now(UTC),
    )
    attachments_raw = data.get("attachments") or []
    if not isinstance(attachments_raw, list):
        raise ValueError("Resend attachments must be a list")

    metadata: dict[str, Any] = {
        "event": "email.received",
        "email_id": email_id,
    }
    subject = data.get("subject")
    if subject is not None:
        metadata["subject"] = str(subject)
    if delivery_id:
        metadata["delivery_id"] = delivery_id
    cc = _addresses(data.get("cc"))
    bcc = _addresses(data.get("bcc"))
    if cc:
        metadata["cc"] = cc
    if bcc:
        metadata["bcc"] = bcc
    thread_id = data.get("thread_id") or data.get("thread")
    if isinstance(thread_id, Mapping):
        thread_id = thread_id.get("id") or thread_id.get("thread_id")
    if thread_id:
        metadata["thread_id"] = str(thread_id)

    # Resend's received webhook is metadata-only; body retrieval is explicit below.
    text = data.get("text")
    if text is None:
        text = ""
    return IncomingEnvelope(
        tenant_id=tenant_id,
        user_id=user_id,
        channel=Channel.EMAIL,
        provider="resend",
        external_message_id=email_id,
        external_thread_id=str(thread_id) if thread_id else None,
        sender=sender,
        recipients=recipients,
        text=str(text),
        attachments=[_attachment(item, index) for index, item in enumerate(attachments_raw)],
        timestamp=timestamp,
        metadata=metadata,
    )


class ResendChannelAdapter:
    """Send email through Resend's official async SDK."""

    name = "resend"

    def __init__(
        self,
        api_key: str | SecretStr,
        from_email: str,
        *,
        webhook_secret: str | SecretStr | None = None,
        sdk: Any | None = None,
    ) -> None:
        key = _secret_value(api_key)
        if not key:
            raise ValueError("Resend API key is required")
        if not from_email.strip():
            raise ValueError("Resend from email is required")
        self._api_key = key
        self.from_email = from_email
        self.webhook_secret = webhook_secret
        self._sdk = sdk

    @property
    def sdk(self) -> Any:
        sdk = self._sdk or resend
        if sdk is None:
            raise RuntimeError("resend SDK is not installed; install resend[async]")
        return sdk

    def _idempotency_key(self, message: OutboundMessage) -> str:
        explicit = message.metadata.get("idempotency_key")
        if explicit is not None:
            explicit_value = str(explicit).strip()
            if not explicit_value:
                raise ValueError("Resend idempotency key cannot be empty")
            return explicit_value
        material = json.dumps(
            {
                "tenant_id": str(message.tenant_id),
                "channel": message.channel.value,
                "recipient": message.recipient,
                "text": message.text,
                "thread_id": message.thread_id,
                "reply_to_id": message.reply_to_id,
            },
            sort_keys=True,
            separators=(",", ":"),
        )
        return hashlib.sha256(material.encode()).hexdigest()

    async def send(self, message: OutboundMessage) -> SendResult:
        if message.channel is not Channel.EMAIL:
            raise ValueError(f"Resend does not support {message.channel.value}")
        sdk = self.sdk
        if self._sdk is None:
            sdk.api_key = self._api_key

        subject = message.metadata.get("subject") or "VAYCA"
        if not isinstance(subject, str):
            subject = str(subject)
        params: dict[str, Any] = {
            "from": self.from_email,
            "to": [message.recipient],
            "subject": subject,
            "text": message.text,
        }
        reply_to = message.metadata.get("reply_to")
        if isinstance(reply_to, str) and reply_to:
            params["reply_to"] = reply_to
        remote_attachments = [
            {"path": attachment.url, "filename": attachment.filename}
            for attachment in message.attachments
            if attachment.url
        ]
        if remote_attachments:
            params["attachments"] = remote_attachments

        response = await sdk.Emails.send_async(
            params,
            {"idempotency_key": self._idempotency_key(message)},
        )
        return SendResult(
            channel=Channel.EMAIL,
            external_message_id=_response_id(response),
            accepted=True,
            provider_response={"provider": self.name},
        )

    def verify_webhook(
        self, raw_body: bytes | str, headers: Mapping[str, str]
    ) -> Mapping[str, Any]:
        """Verify the exact raw body using Resend's official Svix verifier."""

        secret = _secret_value(self.webhook_secret)
        if not secret:
            raise ResendWebhookVerificationError("Resend webhook secret is required")
        payload = raw_body.decode("utf-8") if isinstance(raw_body, bytes) else raw_body
        sdk = self.sdk
        try:
            verified = sdk.Webhooks.verify(
                {
                    "payload": payload,
                    "headers": {
                        "id": _header(headers, "svix-id"),
                        "timestamp": _header(headers, "svix-timestamp"),
                        "signature": _header(headers, "svix-signature"),
                    },
                    "webhook_secret": secret,
                }
            )
        except Exception as exc:
            raise ResendWebhookVerificationError("invalid Resend webhook signature") from exc
        if not isinstance(verified, Mapping):
            raise ResendWebhookVerificationError("Resend webhook payload was not an object")
        return verified

    def normalize_inbound(
        self,
        payload: Mapping[str, Any],
        *,
        tenant_id: UUID,
        user_id: UUID | None = None,
        received_at: datetime | None = None,
        delivery_id: str | None = None,
    ) -> IncomingEnvelope:
        return normalize_resend_inbound(
            payload,
            tenant_id=tenant_id,
            user_id=user_id,
            received_at=received_at,
            delivery_id=delivery_id,
        )

    async def retrieve_received_email(self, email_id: str) -> Any:
        """Retrieve full received-email content only after verified acceptance."""

        if not email_id.strip():
            raise ValueError("email_id is required")
        sdk = self.sdk
        if self._sdk is None:
            sdk.api_key = self._api_key
        return await sdk.Emails.Receiving.get_async(email_id)

    async def get_received_email(self, email_id: str) -> Any:
        """Compatibility alias for the explicit retrieval boundary."""

        return await self.retrieve_received_email(email_id)


ResendEmailAdapter = ResendChannelAdapter
normalize_inbound = normalize_resend_inbound
