"""LoopMessage channel adapter and webhook normalization."""

from __future__ import annotations

import json
import secrets
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import PurePosixPath
from typing import Any
from urllib.parse import urlparse
from uuid import UUID

import httpx
from pydantic import SecretStr

from vayca_agent.domain.enums import Channel
from vayca_agent.domain.messages import (
    IncomingEnvelope,
    MessageAttachment,
    OutboundMessage,
    SendResult,
)

LOOPMESSAGE_SEND_URL = "https://a.loopmessage.com/api/v1/message/send/"
_LOOPMESSAGE_CHANNELS = frozenset({Channel.IMESSAGE, Channel.SMS, Channel.RCS, Channel.WHATSAPP})


class LoopMessageWebhookAuthError(ValueError):
    """Raised when a LoopMessage webhook does not carry the configured token."""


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


def validate_loopmessage_webhook(
    headers: Mapping[str, str], expected_token: str | SecretStr | None
) -> bool:
    """Compare the configured LoopMessage Authorization token safely."""

    configured = _secret_value(expected_token)
    supplied = _header(headers, "authorization")
    return bool(configured and supplied and secrets.compare_digest(supplied, configured))


def require_loopmessage_webhook_auth(
    headers: Mapping[str, str], expected_token: str | SecretStr | None
) -> None:
    """Reject an unauthenticated LoopMessage webhook without exposing its token."""

    if not validate_loopmessage_webhook(headers, expected_token):
        raise LoopMessageWebhookAuthError("invalid LoopMessage webhook authorization")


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
        raise ValueError("LoopMessage timestamp must be an ISO timestamp or epoch")
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError("LoopMessage timestamp must include a timezone")
    return parsed.astimezone(UTC)


def _string(value: Any, *, field: str, required: bool = False) -> str | None:
    if value is None:
        if required:
            raise ValueError(f"LoopMessage webhook missing {field}")
        return None
    if not isinstance(value, str):
        value = str(value)
    if required and not value.strip():
        raise ValueError(f"LoopMessage webhook missing {field}")
    return value


def _attachment(value: Any, index: int) -> MessageAttachment:
    if isinstance(value, str):
        url = value
        parsed = urlparse(url)
        filename = PurePosixPath(parsed.path).name or f"attachment-{index + 1}"
        return MessageAttachment(
            filename=filename,
            content_type="application/octet-stream",
            url=url,
        )
    if not isinstance(value, Mapping):
        raise ValueError("LoopMessage attachment must be an object or URL")
    attachment_url = value.get("url") or value.get("media_url") or value.get("href")
    attachment_filename = value.get("filename") or value.get("name")
    if not attachment_filename and isinstance(attachment_url, str):
        attachment_filename = PurePosixPath(urlparse(attachment_url).path).name
    filename = str(attachment_filename or f"attachment-{index + 1}")
    content_type = str(
        value.get("content_type") or value.get("mime_type") or "application/octet-stream"
    )
    size = value.get("size_bytes") or value.get("size")
    return MessageAttachment(
        filename=filename,
        content_type=content_type,
        url=str(attachment_url) if attachment_url is not None else None,
        size_bytes=int(size) if size is not None else None,
    )


def normalize_loopmessage_inbound(
    payload: Mapping[str, Any],
    *,
    tenant_id: UUID,
    user_id: UUID | None = None,
    received_at: datetime | None = None,
    delivery_id: str | None = None,
) -> IncomingEnvelope:
    """Normalize one authenticated ``message_inbound`` webhook."""

    if payload.get("event") != "message_inbound":
        raise ValueError("unsupported LoopMessage webhook event")

    message_id = _string(payload.get("message_id"), field="message_id", required=True)
    contact = _string(
        payload.get("contact") or payload.get("from") or payload.get("sender"),
        field="contact",
        required=True,
    )
    assert message_id is not None
    assert contact is not None
    channel_value = _string(payload.get("channel"), field="channel", required=True)
    assert channel_value is not None
    try:
        channel = Channel(channel_value)
    except ValueError as exc:
        raise ValueError("unsupported LoopMessage channel") from exc
    if channel not in _LOOPMESSAGE_CHANNELS:
        raise ValueError("unsupported LoopMessage channel")

    group = payload.get("group")
    if isinstance(group, Mapping):
        group_id = group.get("id") or group.get("group_id")
    else:
        group_id = group
    thread_id = payload.get("thread_id") or payload.get("thread") or group_id or contact
    if isinstance(thread_id, Mapping):
        thread_id = thread_id.get("id") or thread_id.get("thread_id")

    attachments_raw = payload.get("attachments") or []
    if not isinstance(attachments_raw, list):
        raise ValueError("LoopMessage attachments must be a list")
    attachments = [_attachment(item, index) for index, item in enumerate(attachments_raw)]

    timestamp = _timestamp(
        payload.get("timestamp") or payload.get("created_at"),
        received_at or datetime.now(UTC),
    )
    provider_metadata: dict[str, Any] = {
        "event": "message_inbound",
        "channel": channel.value,
        "channel_adapter": "loopmessage",
        "recipient": contact,
    }
    webhook_id = delivery_id or _string(payload.get("webhook_id"), field="webhook_id")
    if webhook_id:
        provider_metadata["webhook_id"] = webhook_id
    for key in ("organization_id", "sender", "type", "passthrough"):
        value = payload.get(key)
        if value is not None:
            provider_metadata[key] = value
    if group_id is not None:
        provider_metadata["group_id"] = str(group_id)
    if thread_id is not None:
        provider_metadata["thread_id"] = str(thread_id)
    reply_to_id = payload.get("reply_to_id") or payload.get("in_reply_to")
    context = payload.get("context")
    if reply_to_id is None and isinstance(context, Mapping):
        reply_to_id = context.get("id") or context.get("message_id")
    if reply_to_id is not None:
        provider_metadata["reply_to_id"] = str(reply_to_id)

    recipients = []
    sender_id = _string(payload.get("sender"), field="sender")
    if sender_id and sender_id != contact:
        recipients.append(sender_id)

    return IncomingEnvelope(
        tenant_id=tenant_id,
        user_id=user_id,
        channel=channel,
        provider="loopmessage",
        external_message_id=message_id,
        external_thread_id=str(thread_id) if thread_id is not None else None,
        sender=contact,
        recipients=recipients,
        text=str(payload.get("text") or ""),
        attachments=attachments,
        timestamp=timestamp,
        metadata=provider_metadata,
    )


class LoopMessageChannelAdapter:
    """Send normalized outbound messages through LoopMessage."""

    name = "loopmessage"

    def __init__(
        self,
        api_key: str | SecretStr,
        sender_id: str | None = None,
        webhook_token: str | SecretStr | None = None,
        *,
        client: httpx.AsyncClient | None = None,
        http_client: httpx.AsyncClient | None = None,
        base_url: str = LOOPMESSAGE_SEND_URL,
        timeout: float = 20.0,
    ) -> None:
        key = _secret_value(api_key)
        if not key:
            raise ValueError("LoopMessage API key is required")
        self._api_key = key
        self.sender_id = sender_id
        self.webhook_token = webhook_token
        if client is not None and http_client is not None:
            raise ValueError("provide only one LoopMessage HTTP client")
        injected_client = client or http_client
        self._client = injected_client or httpx.AsyncClient(timeout=timeout)
        self._owns_client = injected_client is None
        self._url = base_url

    async def send(self, message: OutboundMessage) -> SendResult:
        if message.channel not in _LOOPMESSAGE_CHANNELS:
            raise ValueError(f"LoopMessage does not support {message.channel.value}")

        passthrough = message.metadata.get("passthrough", "")
        if not isinstance(passthrough, str):
            passthrough = json.dumps(
                passthrough,
                sort_keys=True,
                separators=(",", ":"),
                default=str,
            )
        if len(passthrough) > 1_000:
            raise ValueError("LoopMessage passthrough must be at most 1000 characters")

        payload: dict[str, Any] = {
            "contact": message.recipient,
            "text": message.text,
            "passthrough": passthrough,
            "channel": message.channel.value,
        }
        if self.sender_id:
            payload["sender"] = self.sender_id
        if message.reply_to_id:
            payload["reply_to_id"] = message.reply_to_id
        urls = [attachment.url for attachment in message.attachments if attachment.url]
        if urls:
            payload["attachments"] = urls
        group_id = message.metadata.get("group_id") or message.metadata.get("group")
        if isinstance(group_id, str) and group_id:
            payload["group"] = group_id
            payload.pop("contact", None)

        response = await self._client.post(
            self._url,
            headers={"Authorization": self._api_key, "Content-Type": "application/json"},
            json=payload,
        )
        try:
            body = response.json()
        except ValueError:
            body = {}
        if not isinstance(body, Mapping):
            body = {}
        message_id = body.get("message_id")
        accepted = response.is_success and body.get("success", True) is not False
        return SendResult(
            channel=message.channel,
            external_message_id=str(message_id) if message_id else None,
            accepted=accepted,
            provider_response={"provider": self.name, "status_code": response.status_code},
        )

    def normalize_inbound(
        self,
        payload: Mapping[str, Any],
        *,
        tenant_id: UUID,
        user_id: UUID | None = None,
        received_at: datetime | None = None,
        delivery_id: str | None = None,
    ) -> IncomingEnvelope:
        return normalize_loopmessage_inbound(
            payload,
            tenant_id=tenant_id,
            user_id=user_id,
            received_at=received_at,
            delivery_id=delivery_id,
        )

    def validate_webhook(self, headers: Mapping[str, str]) -> bool:
        return validate_loopmessage_webhook(headers, self.webhook_token)

    def require_webhook_auth(self, headers: Mapping[str, str]) -> None:
        require_loopmessage_webhook_auth(headers, self.webhook_token)

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    async def __aenter__(self) -> LoopMessageChannelAdapter:
        return self

    async def __aexit__(self, exc_type: Any, exc: Any, traceback: Any) -> None:
        await self.aclose()


# Short aliases keep imports pleasant without adding another adapter implementation.
LoopMessageAdapter = LoopMessageChannelAdapter
normalize_inbound = normalize_loopmessage_inbound
validate_webhook_auth = validate_loopmessage_webhook
