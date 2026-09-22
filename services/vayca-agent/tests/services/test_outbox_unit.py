from types import SimpleNamespace
from uuid import uuid4

from vayca_agent.domain.enums import Channel
from vayca_agent.domain.messages import MessageAttachment
from vayca_agent.services import outbox
from vayca_agent.services.outbox import _provider_outcome


def test_whatsapp_acceptance_without_provider_id_stays_unknown() -> None:
    assert _provider_outcome("whatsapp", True, None) == (
        "unknown",
        "MISSING_PROVIDER_MESSAGE_ID",
    )
    assert _provider_outcome("whatsapp", True, "wamid.synthetic") == ("accepted", None)
    assert _provider_outcome("email", True, None) == ("accepted", None)
    assert _provider_outcome("whatsapp", True, None, adapter_name="console") == ("accepted", None)


async def test_queue_reply_keeps_cta_primary_and_queues_card_follow_up(monkeypatch):
    primary_id, follow_up_id = uuid4(), uuid4()
    inserted = []

    async def fake_enqueue(repo, provider, message, *, key, user_id):
        inserted.append((provider, message, key, user_id))
        row_id = primary_id if len(inserted) == 1 else follow_up_id
        return SimpleNamespace(id=row_id), True

    monkeypatch.setattr(outbox, "enqueue", fake_enqueue)
    work = SimpleNamespace(result={})
    token = outbox.active_inbox.set(work)
    try:
        envelope = SimpleNamespace(
            tenant_id=uuid4(),
            user_id=uuid4(),
            channel=Channel.WHATSAPP,
            provider="whatsapp",
            sender="15552031540",
            external_thread_id="thread-1",
            metadata={"sender": "15552031540", "request_id": "request-1"},
        )
        attachment = MessageAttachment(filename="trip.png", content_type="image/png")
        link = "https://vayca.test/itinerary?trip=00000000-0000-0000-0000-000000000000#" + "a" * 43
        await outbox.queue_reply(
            SimpleNamespace(
                channel_registry=SimpleNamespace(get=lambda name: object()),
                itinerary_base_url="https://vayca.test",
            ),
            SimpleNamespace(),
            envelope,
            "Trip ready\n" + link,
            follow_up_attachments=(attachment,),
        )
    finally:
        outbox.active_inbox.reset(token)

    assert len(inserted) == 2
    assert inserted[0][2] == "response:request-1"
    assert inserted[0][1].attachments == []
    assert inserted[0][1].text == "Trip ready"
    assert inserted[0][1].metadata["whatsapp_cta"] == {
        "display_text": "Open trip",
        "url": link,
    }
    assert inserted[1][2] == "response:request-1:follow_up"
    assert inserted[1][1].attachments == [attachment]
    assert inserted[1][1].text == "Your trip card is ready."
    assert work.result == {
        "delivery_id": str(primary_id),
        "follow_up_delivery_id": str(follow_up_id),
    }
