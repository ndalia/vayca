from __future__ import annotations

import hashlib
import hmac
import json
from datetime import UTC, datetime
from uuid import uuid4

import httpx
import pytest

from vayca_agent.channels.console import ConsoleChannelAdapter
from vayca_agent.channels.loopmessage import (
    LoopMessageChannelAdapter,
    normalize_loopmessage_inbound,
    validate_loopmessage_webhook,
)
from vayca_agent.channels.resend import ResendChannelAdapter, normalize_resend_inbound
from vayca_agent.channels.whatsapp import (
    WhatsAppChannelAdapter,
    normalize_whatsapp_inbound,
    validate_whatsapp_signature,
)
from vayca_agent.domain.enums import Channel
from vayca_agent.domain.messages import MessageAttachment, OutboundMessage


def message(
    channel: Channel,
    *,
    attachments: list[MessageAttachment] | None = None,
    **metadata: object,
) -> OutboundMessage:
    return OutboundMessage(
        tenant_id=uuid4(),
        channel=channel,
        recipient="+15555550123" if channel is not Channel.EMAIL else "traveler@example.com",
        text="Your itinerary is ready.",
        attachments=attachments or [],
        metadata=metadata,
    )


@pytest.mark.asyncio
async def test_console_adapter_keeps_normalized_message() -> None:
    adapter = ConsoleChannelAdapter()
    outbound = message(Channel.TEST)

    result = await adapter.send(outbound)

    assert result.accepted is True
    assert adapter.last_message == outbound


@pytest.mark.asyncio
async def test_loopmessage_send_uses_raw_authorization_and_injected_httpx() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={"message_id": "msg-1", "success": True})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    adapter = LoopMessageChannelAdapter(
        "loop-secret",
        "sender-1",
        client=client,
        base_url="https://loop.test/send",
    )
    try:
        result = await adapter.send(message(Channel.IMESSAGE, passthrough="trip-1"))
    finally:
        await client.aclose()

    assert result.accepted is True
    assert result.external_message_id == "msg-1"
    assert requests[0].headers["Authorization"] == "loop-secret"
    assert requests[0].url == "https://loop.test/send"
    body = json.loads(requests[0].content)
    assert body == {
        "channel": "imessage",
        "contact": "+15555550123",
        "passthrough": "trip-1",
        "sender": "sender-1",
        "text": "Your itinerary is ready.",
    }


def test_loopmessage_auth_and_inbound_normalization() -> None:
    tenant_id = uuid4()
    payload = {
        "event": "message_inbound",
        "webhook_id": "delivery-1",
        "message_id": "message-1",
        "contact": "+15555550123",
        "sender": "sender-1",
        "channel": "sms",
        "text": "hello",
        "timestamp": "2026-09-02T12:00:00Z",
        "attachments": [{"url": "https://cdn.test/ticket.pdf", "filename": "ticket.pdf"}],
    }

    assert validate_loopmessage_webhook({"Authorization": "hook-secret"}, "hook-secret")
    assert not validate_loopmessage_webhook({"Authorization": "wrong"}, "hook-secret")
    envelope = normalize_loopmessage_inbound(payload, tenant_id=tenant_id)

    assert envelope.tenant_id == tenant_id
    assert envelope.external_message_id == "message-1"
    assert envelope.external_thread_id == "+15555550123"
    assert envelope.metadata["webhook_id"] == "delivery-1"
    assert envelope.metadata["channel_adapter"] == "loopmessage"
    assert envelope.metadata["recipient"] == "+15555550123"
    assert envelope.attachments[0].filename == "ticket.pdf"


@pytest.mark.asyncio
async def test_whatsapp_normalizes_signed_photo_and_downloads_media() -> None:
    tenant_id = uuid4()
    payload = {
        "entry": [
            {
                "changes": [
                    {
                        "field": "messages",
                        "value": {
                            "metadata": {
                                "phone_number_id": "phone-1",
                                "display_phone_number": "15550000000",
                            },
                            "contacts": [{"wa_id": "15555550123", "profile": {"name": "Traveler"}}],
                            "messages": [
                                {
                                    "id": "wamid-1",
                                    "from": "15555550123",
                                    "timestamp": "1788444000",
                                    "type": "image",
                                    "image": {
                                        "id": "media-1",
                                        "mime_type": "image/jpeg",
                                        "caption": "my itinerary",
                                    },
                                }
                            ],
                        },
                    }
                ]
            }
        ]
    }
    raw_body = json.dumps(payload).encode()
    signature = "sha256=" + hmac.new(b"app-secret", raw_body, hashlib.sha256).hexdigest()
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.url == "https://graph.test/v21.0/media-1":
            return httpx.Response(
                200,
                json={
                    "url": "https://media.test/download",
                    "mime_type": "image/jpeg",
                    "file_size": 11,
                },
            )
        return httpx.Response(200, content=b"image-bytes", headers={"content-type": "image/jpeg"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        adapter = WhatsAppChannelAdapter(
            access_token="access-token",
            phone_number_id="phone-1",
            app_secret="app-secret",
            verify_token="verify-token",
            graph_base_url="https://graph.test",
            client=client,
        )
        envelopes = normalize_whatsapp_inbound(
            payload,
            tenant_id=tenant_id,
            expected_phone_number_id="phone-1",
        )
        downloaded = await adapter.download_attachment("media-1")

    assert validate_whatsapp_signature(raw_body, signature, "app-secret")
    assert not validate_whatsapp_signature(raw_body, "sha256=wrong", "app-secret")
    assert len(envelopes) == 1
    assert envelopes[0].external_thread_id == "15555550123"
    assert envelopes[0].text == "my itinerary"
    assert envelopes[0].metadata["sender_name"] == "Traveler"
    assert envelopes[0].attachments[0].external_id == "media-1"
    assert downloaded.content == b"image-bytes"
    assert all(request.headers["Authorization"] == "Bearer access-token" for request in requests)


@pytest.mark.asyncio
async def test_whatsapp_draft_flow_send_and_completion():
    sent = []

    def handler(request):
        sent.append(json.loads(request.content))
        return httpx.Response(200, json={"messages": [{"id": "flow-message"}]})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        adapter = WhatsAppChannelAdapter(
            access_token="token",
            phone_number_id="123",
            app_secret="secret",
            verify_token="verify",
            client=client,
        )
        result = await adapter.send(
            message(
                Channel.WHATSAPP,
                whatsapp_flow={
                    "id": "456",
                    "token": "scoped-token",
                    "screen": "PREFERENCE",
                    "cta": "Choose",
                    "data": {"form": "vayca_preference_v1", "options": ["Slow", "Packed"]},
                },
            )
        )
    assert result.accepted
    assert sent[0]["type"] == "interactive"
    assert sent[0]["interactive"]["action"]["parameters"]["mode"] == "draft"
    assert sent[0]["interactive"]["action"]["parameters"]["flow_cta"] == "Choose"
    assert sent[0]["interactive"]["action"]["parameters"]["flow_action_payload"] == {
        "screen": "PREFERENCE",
        "data": {"form": "vayca_preference_v1", "options": ["Slow", "Packed"]},
    }
    payload = {
        "entry": [
            {
                "changes": [
                    {
                        "field": "messages",
                        "value": {
                            "metadata": {"phone_number_id": "123"},
                            "messages": [
                                {
                                    "id": "reply-1",
                                    "from": "15555550123",
                                    "type": "interactive",
                                    "interactive": {
                                        "type": "nfm_reply",
                                        "nfm_reply": {
                                            "response_json": json.dumps(
                                                {"flow_token": "scoped-token", "reminders": "no"}
                                            )
                                        },
                                    },
                                }
                            ],
                        },
                    }
                ]
            }
        ]
    }
    incoming = normalize_whatsapp_inbound(payload, tenant_id=uuid4())
    assert incoming[0].metadata["flow_response"]["reminders"] == "no"
    payload["entry"][0]["changes"][0]["value"]["messages"][0]["interactive"]["nfm_reply"][
        "response_json"
    ] = "bad JSON"
    assert normalize_whatsapp_inbound(payload, tenant_id=uuid4())[0].metadata["flow_response"] == {}


@pytest.mark.asyncio
async def test_whatsapp_typing_indicator_and_reaction_payloads():
    sent = []

    def handler(request):
        sent.append(json.loads(request.content))
        return httpx.Response(200, json={"success": True})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        adapter = WhatsAppChannelAdapter(
            access_token="token",
            phone_number_id="123",
            app_secret="secret",
            verify_token="verify",
            client=client,
        )
        await adapter.send_typing_indicator("wamid-inbound")
        await adapter.send_reaction("15555550123", "wamid-inbound")

    assert sent == [
        {
            "messaging_product": "whatsapp",
            "status": "read",
            "message_id": "wamid-inbound",
            "typing_indicator": {"type": "text"},
        },
        {
            "messaging_product": "whatsapp",
            "recipient_type": "individual",
            "to": "15555550123",
            "type": "reaction",
            "reaction": {"message_id": "wamid-inbound", "emoji": "👍"},
        },
    ]


@pytest.mark.asyncio
async def test_whatsapp_image_send_supports_public_link_and_media_id():
    sent = []

    def handler(request):
        sent.append(json.loads(request.content))
        return httpx.Response(200, json={"messages": [{"id": "image-message"}]})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        adapter = WhatsAppChannelAdapter(
            access_token="token",
            phone_number_id="123",
            app_secret="secret",
            verify_token="verify",
            client=client,
        )
        await adapter.send(
            message(
                Channel.WHATSAPP,
                attachments=[
                    MessageAttachment(
                        filename="paris.png",
                        content_type="image/png",
                        url="https://cdn.example.com/paris.png",
                    )
                ],
            )
        )
        await adapter.send(
            message(
                Channel.WHATSAPP,
                attachments=[
                    MessageAttachment(
                        filename="paris.jpg",
                        content_type="image/jpeg",
                        external_id="media-1",
                    )
                ],
            )
        )
        for invalid in (
            MessageAttachment(
                filename="private.png",
                content_type="image/png",
                url="http://cdn.example.com/private.png",
            ),
            MessageAttachment(
                filename="notes.txt",
                content_type="text/plain",
                url="https://cdn.example.com/notes.txt",
            ),
            MessageAttachment(filename="missing.png", content_type="image/png"),
        ):
            with pytest.raises(ValueError):
                await adapter.send(message(Channel.WHATSAPP, attachments=[invalid]))

    assert sent[0]["type"] == "image"
    assert sent[0]["image"] == {
        "link": "https://cdn.example.com/paris.png",
        "caption": "Your itinerary is ready.",
    }
    assert sent[1]["image"] == {"id": "media-1", "caption": "Your itinerary is ready."}


@pytest.mark.asyncio
async def test_whatsapp_text_enables_link_previews():
    sent = []

    def handler(request):
        sent.append(json.loads(request.content))
        return httpx.Response(200, json={"messages": [{"id": "text-message"}]})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        adapter = WhatsAppChannelAdapter(
            access_token="token",
            phone_number_id="123",
            app_secret="secret",
            verify_token="verify",
            client=client,
        )
        await adapter.send(message(Channel.WHATSAPP))

    assert sent[0]["text"] == {"body": "Your itinerary is ready.", "preview_url": True}


@pytest.mark.asyncio
async def test_whatsapp_choices_render_and_normalize_clicks():
    sent = []

    def handler(request):
        sent.append(json.loads(request.content))
        return httpx.Response(200, json={"messages": [{"id": "choice-message"}]})

    choices = [
        {"id": "vayca:trip:trip-a", "title": "Seattle trip"},
        {"id": "vayca:trip:trip-b", "title": "St Louis trip"},
    ]
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        adapter = WhatsAppChannelAdapter(
            access_token="token",
            phone_number_id="123",
            app_secret="secret",
            verify_token="verify",
            client=client,
        )
        await adapter.send(message(Channel.WHATSAPP, whatsapp_choices=choices))
        await adapter.send(
            message(
                Channel.WHATSAPP,
                whatsapp_choices=choices
                + [
                    {"id": "trip-c", "title": "Third trip"},
                    {"id": "trip-d", "title": "Fourth trip"},
                ],
            )
        )
        with pytest.raises(ValueError):
            await adapter.send(
                message(Channel.WHATSAPP, whatsapp_choices=[{"id": "x", "title": "x" * 21}])
            )
    assert sent[0]["interactive"]["type"] == "button"
    assert sent[0]["interactive"]["action"]["buttons"][0]["reply"] == choices[0]
    assert sent[1]["interactive"]["type"] == "list"
    for reply_type in ("button_reply", "list_reply"):
        payload = {
            "entry": [
                {
                    "changes": [
                        {
                            "field": "messages",
                            "value": {
                                "messages": [
                                    {
                                        "id": "click-1",
                                        "from": "15555550123",
                                        "type": "interactive",
                                        "interactive": {"type": reply_type, reply_type: choices[0]},
                                    }
                                ]
                            },
                        }
                    ]
                }
            ]
        }
        incoming = normalize_whatsapp_inbound(payload, tenant_id=uuid4())[0]
        assert incoming.text == "show my trip"
        assert incoming.metadata["interactive_reply_id"] == choices[0]["id"]


@pytest.mark.asyncio
async def test_whatsapp_private_url_button():
    sent = []

    def handler(request):
        sent.append(json.loads(request.content))
        return httpx.Response(200, json={"messages": [{"id": "url-message"}]})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        adapter = WhatsAppChannelAdapter(
            access_token="token",
            phone_number_id="123",
            app_secret="secret",
            verify_token="verify",
            client=client,
        )
        cta = {
            "url": "https://example.com/itinerary?trip=example#private",
            "display_text": "View my plan",
        }
        await adapter.send(message(Channel.WHATSAPP, whatsapp_cta=cta))
        for invalid in (
            "javascript:alert(1)",
            "http://example.com",
            "https://user:secret@example.com",
        ):
            with pytest.raises(ValueError):
                await adapter.send(message(Channel.WHATSAPP, whatsapp_cta={**cta, "url": invalid}))
    assert len(sent) == 1
    interactive = sent[0]["interactive"]
    assert interactive["type"] == "cta_url"
    assert interactive["action"] == {"name": "cta_url", "parameters": cta}
    assert "#private" not in interactive["body"]["text"]


class FakeResendSDK:
    class Emails:
        sent: list[tuple[dict[str, object], dict[str, object]]] = []
        retrieved: list[str] = []

        class Receiving:
            @classmethod
            async def get_async(cls, email_id: str) -> dict[str, str]:
                FakeResendSDK.Emails.retrieved.append(email_id)
                return {"id": email_id, "text": "full body"}

        @classmethod
        async def send_async(
            cls, params: dict[str, object], options: dict[str, object]
        ) -> dict[str, str]:
            cls.sent.append((params, options))
            return {"id": "email-1"}

    class Webhooks:
        payload: str = ""

        @classmethod
        def verify(cls, options: dict[str, object]) -> dict[str, object]:
            cls.payload = str(options["payload"])
            return {"type": "email.received", "data": {"email_id": "email-1", "from": "a@test"}}


@pytest.mark.asyncio
async def test_resend_async_send_verify_and_retrieve_boundary() -> None:
    adapter = ResendChannelAdapter(
        "resend-secret",
        "agent@example.com",
        webhook_secret="whsec-test",
        sdk=FakeResendSDK,
    )
    result = await adapter.send(
        message(Channel.EMAIL, subject="Trip update", idempotency_key="idem-1")
    )
    verified = adapter.verify_webhook(
        '{"type":"email.received"}',
        {"svix-id": "svix-1", "svix-timestamp": "1", "svix-signature": "v1,signature"},
    )
    received = await adapter.retrieve_received_email("email-1")

    assert result.accepted is True
    assert result.external_message_id == "email-1"
    assert FakeResendSDK.Emails.sent[0][1] == {"idempotency_key": "idem-1"}
    assert FakeResendSDK.Emails.sent[0][0]["subject"] == "Trip update"
    assert FakeResendSDK.Webhooks.payload == '{"type":"email.received"}'
    assert verified["type"] == "email.received"
    assert received["text"] == "full body"


def test_resend_received_event_is_metadata_only_until_retrieval() -> None:
    envelope = normalize_resend_inbound(
        {
            "type": "email.received",
            "data": {
                "email_id": "email-1",
                "from": "traveler@example.com",
                "to": ["agent@example.com"],
                "subject": "Reservation",
                "attachments": [
                    {
                        "id": "att-1",
                        "filename": "receipt.pdf",
                        "content_type": "application/pdf",
                    }
                ],
            },
        },
        tenant_id=uuid4(),
        delivery_id="svix-1",
        received_at=datetime(2026, 9, 2, tzinfo=UTC),
    )

    assert envelope.channel is Channel.EMAIL
    assert envelope.text == ""
    assert envelope.metadata["delivery_id"] == "svix-1"
    assert envelope.attachments[0].external_id == "att-1"
    assert envelope.attachments[0].storage_key is None
