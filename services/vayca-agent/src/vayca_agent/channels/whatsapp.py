"""Direct Meta WhatsApp Cloud API adapter."""

from __future__ import annotations

import hashlib
import hmac
import json
import mimetypes
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import PurePath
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


class WhatsAppWebhookAuthError(ValueError):
    """Raised when Meta webhook verification fails."""


def normalize_whatsapp_statuses(payload, expected_phone_number_id: str):
    """Read status notifications only for the configured receiving business number."""
    entries = payload.get("entry")
    for entry in entries if isinstance(entries, list) else []:
        if not isinstance(entry, Mapping):
            continue
        changes = entry.get("changes")
        for change in changes if isinstance(changes, list) else []:
            if not isinstance(change, Mapping) or change.get("field") != "messages":
                continue
            value = change.get("value")
            if not isinstance(value, Mapping):
                continue
            metadata = value.get("metadata")
            if (
                not isinstance(metadata, Mapping)
                or metadata.get("phone_number_id") != expected_phone_number_id
            ):
                continue
            statuses = value.get("statuses")
            for item in statuses if isinstance(statuses, list) else []:
                if (
                    isinstance(item, Mapping)
                    and isinstance(item.get("id"), str)
                    and 1 <= len(item["id"]) <= 300
                    and isinstance(item.get("recipient_id"), str)
                    and 1 <= len(item["recipient_id"]) <= 500
                    and isinstance(item.get("status"), str)
                    and item["status"] in {"sent", "delivered", "read", "failed"}
                ):
                    yield item["id"], item["recipient_id"], item["status"]


@dataclass(frozen=True, slots=True)
class DownloadedAttachment:
    content: bytes
    content_type: str
    size_bytes: int


def _secret(value: str | SecretStr) -> str:
    return value.get_secret_value() if isinstance(value, SecretStr) else value


def validate_whatsapp_signature(
    raw_body: bytes,
    supplied_signature: str | None,
    app_secret: str | SecretStr,
) -> bool:
    if not supplied_signature or not supplied_signature.startswith("sha256="):
        return False
    expected = hmac.new(_secret(app_secret).encode(), raw_body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(supplied_signature[7:], expected)


def normalize_whatsapp_inbound(
    payload: Mapping[str, Any],
    *,
    tenant_id: UUID,
    user_id: UUID | None = None,
    expected_phone_number_id: str | None = None,
    received_at: datetime | None = None,
) -> list[IncomingEnvelope]:
    """Normalize every message in one signed Meta webhook delivery."""

    envelopes: list[IncomingEnvelope] = []
    entries = payload.get("entry")
    if not isinstance(entries, list):
        return envelopes
    for entry in entries:
        if not isinstance(entry, Mapping):
            continue
        changes = entry.get("changes")
        if not isinstance(changes, list):
            continue
        for change in changes:
            if not isinstance(change, Mapping) or change.get("field") != "messages":
                continue
            value = change.get("value")
            if not isinstance(value, Mapping):
                continue
            metadata = value.get("metadata")
            metadata = metadata if isinstance(metadata, Mapping) else {}
            phone_number_id = str(metadata.get("phone_number_id") or "")
            if expected_phone_number_id and phone_number_id != expected_phone_number_id:
                continue
            contacts = value.get("contacts")
            contacts = contacts if isinstance(contacts, list) else []
            contact_names = {
                str(contact.get("wa_id")): str(profile.get("name"))
                for contact in contacts
                if isinstance(contact, Mapping)
                for profile in [contact.get("profile")]
                if isinstance(profile, Mapping) and profile.get("name")
            }
            messages = value.get("messages")
            if not isinstance(messages, list):
                continue
            for message in messages:
                if not isinstance(message, Mapping):
                    continue
                message_id = str(message.get("id") or "").strip()
                sender = str(message.get("from") or "").strip()
                if not message_id or not sender:
                    continue
                message_type = str(message.get("type") or "unknown")
                body = message.get(message_type)
                body = body if isinstance(body, Mapping) else {}
                text = str(body.get("body") or body.get("caption") or "")
                interactive_reply_id = None
                if message_type == "interactive" and body.get("type") in {
                    "button_reply",
                    "list_reply",
                }:
                    reply = body.get(body["type"])
                    if isinstance(reply, Mapping) and isinstance(reply.get("id"), str):
                        interactive_reply_id = reply["id"]
                        text = (
                            "show my trip" if interactive_reply_id.startswith("vayca:trip:") else ""
                        )
                flow_response = None
                if message_type == "interactive" and body.get("type") == "nfm_reply":
                    reply = body.get("nfm_reply")
                    raw = reply.get("response_json") if isinstance(reply, Mapping) else None
                    try:
                        parsed = (
                            json.loads(raw) if isinstance(raw, str) and len(raw) <= 50_000 else None
                        )
                        flow_response = parsed if isinstance(parsed, dict) else {}
                    except ValueError:
                        flow_response = {}
                attachments: list[MessageAttachment] = []
                media_id = body.get("id") if message_type in {"image", "document"} else None
                if media_id:
                    content_type = str(body.get("mime_type") or "application/octet-stream")
                    suffix = mimetypes.guess_extension(content_type.partition(";")[0]) or ""
                    filename = str(body.get("filename") or f"{media_id}{suffix}")
                    attachments.append(
                        MessageAttachment(
                            filename=PurePath(filename).name,
                            content_type=content_type,
                            external_id=str(media_id),
                        )
                    )
                timestamp = received_at or datetime.now(UTC)
                raw_timestamp = message.get("timestamp")
                if raw_timestamp is not None:
                    try:
                        timestamp = datetime.fromtimestamp(int(str(raw_timestamp)), tz=UTC)
                    except (TypeError, ValueError, OverflowError):
                        pass
                context = message.get("context")
                context = context if isinstance(context, Mapping) else {}
                envelopes.append(
                    IncomingEnvelope(
                        tenant_id=tenant_id,
                        user_id=user_id,
                        channel=Channel.WHATSAPP,
                        provider="whatsapp",
                        external_message_id=message_id,
                        external_thread_id=sender,
                        sender=sender,
                        recipients=[str(metadata.get("display_phone_number") or phone_number_id)],
                        text=text,
                        attachments=attachments,
                        timestamp=timestamp,
                        metadata={
                            "channel_adapter": "whatsapp",
                            "message_type": message_type,
                            "phone_number_id": phone_number_id,
                            "sender_name": contact_names.get(sender),
                            "reply_to_id": context.get("id"),
                            **(
                                {"interactive_reply_id": interactive_reply_id}
                                if interactive_reply_id
                                else {}
                            ),
                            **(
                                {"flow_response": flow_response}
                                if flow_response is not None
                                else {}
                            ),
                        },
                    )
                )
    return envelopes


class WhatsAppChannelAdapter:
    name = "whatsapp"

    def __init__(
        self,
        *,
        access_token: str | SecretStr,
        phone_number_id: str,
        app_secret: str | SecretStr,
        verify_token: str | SecretStr,
        api_version: str = "v21.0",
        graph_base_url: str = "https://graph.facebook.com",
        client: httpx.AsyncClient | None = None,
        max_download_bytes: int = 10 * 1024 * 1024,
    ) -> None:
        self._access_token = _secret(access_token)
        self.phone_number_id = phone_number_id
        self._app_secret = app_secret
        self._verify_token = _secret(verify_token)
        self._base = f"{graph_base_url.rstrip('/')}/{api_version}"
        self._client = client or httpx.AsyncClient(timeout=20)
        self._owns_client = client is None
        self.max_download_bytes = max_download_bytes

    def verify_challenge(self, mode: str | None, token: str | None, challenge: str) -> str:
        if mode != "subscribe" or not token or not hmac.compare_digest(token, self._verify_token):
            raise WhatsAppWebhookAuthError("invalid WhatsApp verification token")
        return challenge

    def require_webhook_auth(self, raw_body: bytes, headers: Mapping[str, str]) -> None:
        supplied = next(
            (value for key, value in headers.items() if key.casefold() == "x-hub-signature-256"),
            None,
        )
        if not validate_whatsapp_signature(raw_body, supplied, self._app_secret):
            raise WhatsAppWebhookAuthError("invalid WhatsApp webhook signature")

    def normalize_inbound(
        self,
        payload: Mapping[str, Any],
        *,
        tenant_id: UUID,
        user_id: UUID | None = None,
        received_at: datetime | None = None,
    ) -> list[IncomingEnvelope]:
        return normalize_whatsapp_inbound(
            payload,
            tenant_id=tenant_id,
            user_id=user_id,
            expected_phone_number_id=self.phone_number_id,
            received_at=received_at,
        )

    async def download_attachment(self, media_id: str) -> DownloadedAttachment:
        headers = {"Authorization": f"Bearer {self._access_token}"}
        metadata_response = await self._client.get(f"{self._base}/{media_id}", headers=headers)
        metadata_response.raise_for_status()
        metadata = metadata_response.json()
        if not isinstance(metadata, Mapping) or not metadata.get("url"):
            raise ValueError("WhatsApp media metadata did not include a download URL")
        declared = int(metadata.get("file_size") or 0)
        if declared > self.max_download_bytes:
            raise ValueError("WhatsApp attachment exceeds the 10 MB limit")
        content = bytearray()
        async with self._client.stream("GET", str(metadata["url"]), headers=headers) as response:
            response.raise_for_status()
            response_size = int(response.headers.get("content-length", "0") or 0)
            if response_size > self.max_download_bytes:
                raise ValueError("WhatsApp attachment exceeds the 10 MB limit")
            async for chunk in response.aiter_bytes():
                content.extend(chunk)
                if len(content) > self.max_download_bytes:
                    raise ValueError("WhatsApp attachment exceeds the 10 MB limit")
        content_type = str(
            metadata.get("mime_type")
            or response.headers.get("content-type")
            or "application/octet-stream"
        ).partition(";")[0]
        return DownloadedAttachment(bytes(content), content_type, len(content))

    async def upload_media(
        self,
        content: bytes,
        *,
        filename: str = "vayca-image.png",
        content_type: str = "image/png",
    ) -> str:
        """Upload private bytes to Meta and return its recipient-scoped media ID."""

        media_type = content_type.partition(";")[0].strip().casefold()
        if not content or len(content) > self.max_download_bytes:
            raise ValueError("WhatsApp media must be between 1 byte and 10 MB")
        if not media_type.startswith("image/"):
            raise ValueError("WhatsApp media uploads must be images")
        safe_filename = PurePath(filename).name or "vayca-image.png"
        response = await self._client.post(
            f"{self._base}/{self.phone_number_id}/media",
            headers={"Authorization": f"Bearer {self._access_token}"},
            data={"messaging_product": "whatsapp", "type": media_type},
            files={"file": (safe_filename, content, media_type)},
        )
        response.raise_for_status()
        body = response.json()
        media_id = body.get("id") if isinstance(body, Mapping) else None
        if not isinstance(media_id, str) or not 1 <= len(media_id) <= 500:
            raise ValueError("WhatsApp media upload did not return a media ID")
        return media_id

    async def send_typing_indicator(self, message_id: str) -> None:
        """Mark an inbound message read and show Vayca composing a reply."""

        if not isinstance(message_id, str) or not 1 <= len(message_id) <= 300:
            raise ValueError("WhatsApp typing indicators require a valid message ID")
        response = await self._client.post(
            f"{self._base}/{self.phone_number_id}/messages",
            headers={"Authorization": f"Bearer {self._access_token}"},
            json={
                "messaging_product": "whatsapp",
                "status": "read",
                "message_id": message_id,
                "typing_indicator": {"type": "text"},
            },
        )
        response.raise_for_status()

    async def send_reaction(self, recipient: str, message_id: str, emoji: str = "👍") -> None:
        """React to an inbound message without creating an outbound chat message."""

        if not isinstance(recipient, str) or not 1 <= len(recipient) <= 500:
            raise ValueError("WhatsApp reactions require a valid recipient")
        if not isinstance(message_id, str) or not 1 <= len(message_id) <= 300:
            raise ValueError("WhatsApp reactions require a valid message ID")
        if not isinstance(emoji, str) or not 1 <= len(emoji) <= 8:
            raise ValueError("WhatsApp reactions require a valid emoji")
        response = await self._client.post(
            f"{self._base}/{self.phone_number_id}/messages",
            headers={"Authorization": f"Bearer {self._access_token}"},
            json={
                "messaging_product": "whatsapp",
                "recipient_type": "individual",
                "to": recipient,
                "type": "reaction",
                "reaction": {"message_id": message_id, "emoji": emoji},
            },
        )
        response.raise_for_status()

    async def send(self, message: OutboundMessage) -> SendResult:
        if message.channel is not Channel.WHATSAPP:
            raise ValueError("WhatsApp adapter only supports the whatsapp channel")
        payload = {
            "messaging_product": "whatsapp",
            "recipient_type": "individual",
            "to": message.recipient,
            "type": "text",
            # WhatsApp only renders an OG card when preview_url is enabled.
            "text": {"body": message.text, "preview_url": True},
        }
        flow = message.metadata.get("whatsapp_flow")
        choices = message.metadata.get("whatsapp_choices")
        cta = message.metadata.get("whatsapp_cta")
        if message.attachments:
            if len(message.attachments) != 1:
                raise ValueError("WhatsApp supports one outbound image per message")
            if choices or cta or flow:
                raise ValueError("WhatsApp image messages cannot include interactive metadata")
            attachment = message.attachments[0]
            if not attachment.content_type.casefold().startswith("image/"):
                raise ValueError("WhatsApp outbound attachments must be images")
            source: dict[str, str]
            if attachment.url:
                parsed = urlparse(attachment.url)
                if (
                    parsed.scheme != "https"
                    or not parsed.hostname
                    or parsed.username
                    or parsed.password
                ):
                    raise ValueError("WhatsApp image links require HTTPS without credentials")
                source = {"link": attachment.url}
            elif attachment.external_id:
                source = {"id": attachment.external_id}
            else:
                raise ValueError("WhatsApp outbound images require a public URL or media ID")
            payload.pop("text")
            payload["type"] = "image"
            payload["image"] = {
                **source,
                **({"caption": message.text[:1024]} if message.text else {}),
            }
        elif isinstance(choices, list) and choices:
            if len(choices) > 10 or len(message.text) > 1024:
                raise ValueError("Interactive choices exceed WhatsApp limits")
            if any(
                not isinstance(c, Mapping)
                or not isinstance(c.get("id"), str)
                or not c["id"]
                or len(c["id"]) > 200
                or not isinstance(c.get("title"), str)
                or not c["title"]
                or len(c["title"]) > 20
                for c in choices
            ):
                raise ValueError("Invalid WhatsApp choice")
            payload.pop("text")
            payload["type"] = "interactive"
            payload["interactive"] = {
                "type": "button" if len(choices) <= 3 else "list",
                "body": {"text": message.text},
                "action": {"buttons": [{"type": "reply", "reply": dict(c)} for c in choices]}
                if len(choices) <= 3
                else {
                    "button": "Choose an option",
                    "sections": [{"rows": [dict(c) for c in choices]}],
                },
            }
        elif isinstance(cta, Mapping):
            url = cta.get("url")
            label = cta.get("display_text")
            if (
                not isinstance(url, str)
                or len(url) > 2000
                or not isinstance(label, str)
                or not 1 <= len(label) <= 20
                or len(message.text) > 1024
            ):
                raise ValueError("Invalid WhatsApp URL button")
            parsed = urlparse(url)
            if (
                parsed.scheme != "https"
                or not parsed.hostname
                or parsed.username
                or parsed.password
            ):
                raise ValueError("WhatsApp URL buttons require HTTPS without credentials")
            payload.pop("text")
            payload["type"] = "interactive"
            payload["interactive"] = {
                "type": "cta_url",
                "body": {"text": message.text},
                "action": {"name": "cta_url", "parameters": dict(cta)},
            }
        elif isinstance(flow, Mapping):
            flow_id = str(flow.get("id", ""))
            token = flow.get("token")
            screen = flow.get("screen", "WELCOME")
            mode = flow.get("mode", "draft")
            cta = flow.get("cta", "Get started")
            data = flow.get("data")
            if (
                not flow_id.isdigit()
                or not isinstance(token, str)
                or not token
                or not isinstance(screen, str)
                or not 1 <= len(screen) <= 100
                or not isinstance(mode, str)
                or mode not in {"draft", "published"}
                or not isinstance(cta, str)
                or not 1 <= len(cta) <= 20
                or (data is not None and not isinstance(data, Mapping))
            ):
                raise ValueError("Flow requires its configured ID and a scoped token")
            payload.pop("text")
            payload["type"] = "interactive"
            payload["interactive"] = {
                "type": "flow",
                "body": {"text": message.text[:1024]},
                "action": {
                    "name": "flow",
                    "parameters": {
                        "flow_message_version": "3",
                        "mode": mode,
                        "flow_id": flow_id,
                        "flow_token": token,
                        "flow_cta": cta,
                        "flow_action": "navigate",
                        "flow_action_payload": {
                            "screen": screen,
                            **({"data": dict(data)} if isinstance(data, Mapping) else {}),
                        },
                    },
                },
            }
        response = await self._client.post(
            f"{self._base}/{self.phone_number_id}/messages",
            headers={"Authorization": f"Bearer {self._access_token}"},
            json=payload,
        )
        response.raise_for_status()
        body = response.json()
        messages = body.get("messages") if isinstance(body, Mapping) else None
        first = messages[0] if isinstance(messages, list) and messages else None
        external_id = first.get("id") if isinstance(first, Mapping) else None
        return SendResult(
            channel=Channel.WHATSAPP,
            external_message_id=str(external_id) if external_id else None,
            accepted=True,
            provider_response={"provider": self.name, "status_code": response.status_code},
        )

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()


__all__ = [
    "DownloadedAttachment",
    "WhatsAppChannelAdapter",
    "WhatsAppWebhookAuthError",
    "normalize_whatsapp_inbound",
    "validate_whatsapp_signature",
]
