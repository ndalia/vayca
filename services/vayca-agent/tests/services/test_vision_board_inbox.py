from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest

from vayca_agent.domain.messages import IncomingEnvelope
from vayca_agent.services.vision_board_inbox import (
    InspirationInference,
    _fallback_inference,
    _infer,
    _trip_card_caption,
    image_intent,
    pending_trip_card_id,
    trip_card_declined,
    trip_card_intent,
    trip_photo_declined,
)


def test_image_intent_accepts_conversation_and_ignores_unrelated_captions() -> None:
    assert image_intent("Can you keep this photo for my Paris inspiration?")
    assert image_intent("I want something to plan for Paris")
    assert not image_intent("Here is my flight booking")


def test_trip_card_requires_a_non_negated_explicit_request() -> None:
    assert trip_card_intent("Make a trip card for my Paris photo")
    assert trip_card_intent("Create a card for my trip")
    assert not trip_card_intent("Don't make a trip card with this photo")
    assert not trip_card_intent("Don't create a card for my trip")
    assert not trip_card_intent("I don't think we should create a card for my trip")
    assert not trip_card_intent("Make a trip card, never mind")
    assert not trip_card_intent("The trip card isn't needed")
    assert not trip_card_intent("Does the trip card include my dates?")


def test_pending_trip_card_is_active_trip_scoped_and_expires() -> None:
    trip_id = uuid4()
    metadata = {
        "active_trip_id": str(trip_id),
        "pending_trip_card": {
            "trip_id": str(trip_id),
            "expires_at": (datetime.now(UTC) + timedelta(hours=1)).isoformat(),
        },
    }
    assert pending_trip_card_id(metadata) == trip_id
    assert (
        pending_trip_card_id(
            {
                **metadata,
                "pending_trip_card": {
                    **metadata["pending_trip_card"],
                    "expires_at": (datetime.now(UTC) - timedelta(seconds=1)).isoformat(),
                },
            }
        )
        is None
    )
    assert pending_trip_card_id({**metadata, "active_trip_id": str(uuid4())}) is None
    assert trip_card_declined("No thanks")
    assert trip_card_declined("No, thanks.")
    assert trip_card_declined("No, thank you")
    assert trip_card_declined("No thanks, maybe later")
    assert trip_card_declined("Not now, thanks")
    assert trip_card_declined("Don't make a trip card")
    assert trip_card_declined("Don't create a card for my trip")
    assert trip_card_declined("Don't use this photo")
    assert trip_card_declined("I don't like this photo")
    assert trip_card_declined("I don't want you to use this photo")
    assert trip_photo_declined("Don't use this photo")
    assert trip_photo_declined("Please don't use the attached photo")
    assert trip_photo_declined("Don't use attached picture")
    assert trip_photo_declined("I don't want you to use this photo")
    assert trip_photo_declined("Don't use it", has_attachment=True)
    assert trip_photo_declined("Please don't use that", has_attachment=True)
    assert trip_photo_declined("Don't use this", has_attachment=True)
    assert trip_photo_declined("Don't use these", has_attachment=True)
    assert trip_photo_declined("I don't like this", has_attachment=True)
    assert trip_photo_declined("Not that", has_attachment=True)
    assert not trip_photo_declined("Don't use it")
    assert not trip_photo_declined("Don't use this")
    assert not trip_photo_declined("Don't create a card for my trip")
    assert not trip_photo_declined("No thanks")
    assert trip_card_declined("I don't want this photo")
    assert trip_card_declined("I don't think we should create a trip card")
    assert trip_card_declined("I don't think we should create a card for my trip")
    assert trip_card_declined("I don’t think we should create a card for my trip")
    assert trip_card_declined("The trip card is not needed")
    assert trip_card_declined("The trip card isn't needed")
    assert trip_card_declined("The trip card isn’t needed")
    assert trip_card_declined("No trip card, please")
    assert not trip_card_declined("I don't like taking photos")
    assert not trip_card_declined("Does the trip card not include my dates?")
    assert not trip_card_declined("Why is there no trip card?")
    assert not trip_card_declined("No trip card, right?")
    assert not trip_card_declined("I don't know what the trip card contains")
    assert not trip_card_declined("What should I not miss in Kyoto?")
    assert not trip_card_declined("Here is my photo")


def test_trip_card_caption_keeps_dates_travelers_and_three_highlights() -> None:
    caption = _trip_card_caption(
        {
            "trip": {
                "name": "Autumn trip",
                "destination": "Tokyo",
                "starts_on": "2026-10-01",
                "ends_on": "2026-10-05",
            },
            "items": [
                {"kind": "flight", "title": "Flight to Tokyo", "status": "booked"},
                {"kind": "activity", "title": "TeamLab", "status": "planned"},
                {"kind": "dining", "title": "Sushi dinner", "status": "planned"},
                {"kind": "activity", "title": "Meiji Shrine", "status": "planned"},
                {"kind": "activity", "title": "Extra stop", "status": "planned"},
                {"kind": "activity", "title": "Cancelled stop", "status": "cancelled"},
            ],
        },
        ["Neha", "Alex"],
    )

    assert "Autumn trip · Tokyo · 2026-10-01 – 2026-10-05" in caption
    assert "Travelers: Neha, Alex" in caption
    assert "Highlights: TeamLab · Sushi dinner · Meiji Shrine" in caption
    assert "Flight to Tokyo" not in caption
    assert "Extra stop" not in caption
    assert "Cancelled stop" not in caption

    long_caption = _trip_card_caption(
        {
            "trip": {"name": "A" * 200, "starts_on": "2026-10-01", "ends_on": "2026-10-05"},
            "items": [
                {"kind": "activity", "title": "B" * 300, "status": "planned"} for _ in range(6)
            ],
        },
        ["C" * 200 for _ in range(8)],
    )
    assert len(long_caption) < 1024


def test_image_fallback_uses_caption_or_safe_generic_title() -> None:
    envelope = SimpleNamespace(text="Save this photo to my Paris vision board")
    assert _fallback_inference(envelope, "IMG_1234.jpg").title == "Saved image inspiration"


@pytest.mark.asyncio
async def test_image_inference_uses_structured_vision_when_configured() -> None:
    tenant_id, user_id = uuid4(), uuid4()
    envelope = IncomingEnvelope(
        tenant_id=tenant_id,
        user_id=user_id,
        channel="whatsapp",
        provider="whatsapp",
        external_message_id="message",
        sender="15551234567",
        text="Save this to my Paris vision board",
        timestamp="2026-09-10T12:00:00Z",
    )

    class Router:
        async def generate_structured(self, request):
            assert request.task_type == "vision_board_inspiration"
            assert request.response_schema is InspirationInference
            assert request.messages[1][1][1]["type"] == "image_url"
            return SimpleNamespace(
                structured_output=InspirationInference(
                    title="Quiet market",
                    location="Paris",
                    activity="Browse local food stalls",
                    description="A covered market scene",
                    evidence=["Market sign visible"],
                    confidence=0.92,
                )
            )

    runtime = SimpleNamespace(coordinator=SimpleNamespace(model_router=Router()))
    result = await _infer(
        runtime,
        envelope,
        b"image-bytes",
        filename="market.jpg",
        content_type="image/jpeg",
    )
    assert result.title == "Quiet market"
    assert result.location == "Paris"
    assert result.confidence == 0.92
