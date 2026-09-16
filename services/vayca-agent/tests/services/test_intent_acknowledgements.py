from types import SimpleNamespace

import pytest

from vayca_agent.services.conversation_intent import _clarification_text, classify
from vayca_agent.services.modeling import ModelRouter, ModelTier


class NoCallProvider:
    def __init__(self):
        self.calls = 0

    async def generate_structured(self, request, *, tier):
        self.calls += 1
        raise AssertionError("short acknowledgement should not call the model")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("text", "prefix"),
    [
        ("Hi", "Hi!"),
        ("Thanks", "You're welcome!"),
        ("yes", "I'm not sure what you're confirming."),
        ("no.", "I'm not sure what you're confirming."),
    ],
)
async def test_short_acknowledgements_are_concise_and_model_free(text, prefix):
    provider = NoCallProvider()
    coordinator = SimpleNamespace(model_router=ModelRouter({ModelTier.FAST: provider}))
    envelope = SimpleNamespace(text=text, metadata={})

    assert await classify(coordinator, envelope) is None
    reply = _clarification_text(text)
    assert reply is not None and reply.startswith(prefix)
    assert len(reply) < 120
    assert provider.calls == 0
