from types import SimpleNamespace
from uuid import uuid4

import pytest

from vayca_agent.domain.messages import IncomingEnvelope
from vayca_agent.services.vision_board_inbox import (
    InspirationInference,
    _fallback_inference,
    _infer,
    image_intent,
)


def test_image_intent_accepts_conversation_and_ignores_unrelated_captions() -> None:
    assert image_intent("Can you keep this photo for my Paris inspiration?")
    assert image_intent("I want something to plan for Paris")
    assert not image_intent("Here is my flight booking")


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
