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
    trip_card_intent,
)


def test_image_intent_accepts_conversation_and_ignores_unrelated_captions() -> None:
    assert image_intent("Can you keep this photo for my Paris inspiration?")
    assert image_intent("I want something to plan for Paris")
    assert not image_intent("Here is my flight booking")


def test_trip_card_requires_a_non_negated_explicit_request() -> None:
    assert trip_card_intent("Make a trip card for my Paris photo")
    assert trip_card_intent("Create a card for my trip")
    assert not trip_card_intent("Don't make a trip card with this photo")
    assert not trip_card_intent("Make a trip card, never mind")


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
