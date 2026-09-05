from types import SimpleNamespace

import pytest

from vayca_agent.services.conversation_learning import (
    MemorySuggestion,
    learning_candidate,
    suggest_memory,
)


@pytest.mark.asyncio
async def test_learner_requires_literal_evidence_and_preserves_actual_usage():
    class Model:
        quote = "I usually avoid tight connections"

        def with_structured_output(self, schema, include_raw):
            assert schema is MemorySuggestion and include_raw
            return self

        async def ainvoke(self, messages):
            assert messages[-1] == ("human", "I usually avoid tight connections")
            return {
                "parsed": MemorySuggestion(
                    key="connection_preference", value="avoid tight connections", quote=self.quote
                ),
                "raw": SimpleNamespace(usage_metadata={"input_tokens": 123, "output_tokens": 40}),
            }

    model = Model()
    suggestion, usage = await suggest_memory(model, model.quote)
    assert suggestion["key"] == "connection_preference"
    assert usage == {"input_tokens": 123, "output_tokens": 40}
    model.quote += "."
    suggestion, _ = await suggest_memory(model, "I usually avoid tight connections")
    assert suggestion["quote"] == "I usually avoid tight connections"
    model.quote = "invented evidence"
    assert (await suggest_memory(model, "I usually avoid tight connections"))[0] is None
    assert learning_candidate("I usually avoid tight connections")
    assert not learning_candidate("What is the weather when I go?")
    assert not learning_candidate("I always prefer aisle " * 100)
