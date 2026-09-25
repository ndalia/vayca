from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import uuid4

import pytest

from vayca_agent.db.session import active_inbox
from vayca_agent.domain.enums import Channel
from vayca_agent.domain.messages import IncomingEnvelope, MessageAttachment
from vayca_agent.services import outbox


@pytest.mark.asyncio
async def test_trip_card_photo_and_open_trip_cta_are_queued_as_separate_messages(monkeypatch):
    tenant_id, user_id = uuid4(), uuid4()
    envelope = IncomingEnvelope(
        tenant_id=tenant_id,
        user_id=user_id,
        channel=Channel.WHATSAPP,
        provider="whatsapp",
        external_message_id="card-message",
        external_thread_id="card-thread",
        sender="15551234567",
        text="Make a trip card",
        timestamp=datetime.now(UTC),
    )
    attachment = MessageAttachment(
        filename="trip.jpg", content_type="image/jpeg", external_id="media"
    )
    trip_id = uuid4()
    link = f"https://vayca.example/itinerary?trip={trip_id}#{uuid4()}." + "a" * 43
    sent = []

    async def capture_enqueue(_repo, _provider, message, **_kwargs):
        delivery = SimpleNamespace(id=uuid4())
        sent.append((message, delivery))
        return delivery, True

    monkeypatch.setattr(outbox, "enqueue", capture_enqueue)
    coordinator = type(
        "Coordinator",
        (),
        {"channel_registry": {"whatsapp": object()}, "itinerary_base_url": "https://vayca.example"},
    )()
    inbox_token = active_inbox.set((tenant_id, user_id, uuid4(), uuid4()))
    try:
        await outbox.queue_reply(
            coordinator,
            object(),
            envelope,
            "Trip photo card\n\nTokyo · 2026-10-01 – 2026-10-05",
            attachments=[attachment],
            follow_up="Your trip is ready.\n" + link,
        )
    finally:
        active_inbox.reset(inbox_token)

    assert len(sent) == 2
    assert sent[0][0].attachments == [attachment]
    assert "whatsapp_cta" not in sent[0][0].metadata
    assert sent[1][0].attachments == []
    assert sent[1][0].text == "Your trip is ready."
    assert sent[1][0].metadata["whatsapp_cta"] == {"display_text": "Open trip", "url": link}
    assert sent[1][0].metadata["requires_delivery_id"] == str(sent[0][1].id)
