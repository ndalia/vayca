from __future__ import annotations

import json
from types import SimpleNamespace

import httpx
import pytest
from pydantic import BaseModel, ConfigDict, Field

from vayca_agent.services.modeling import (
    ModelRequest,
    ModelResponse,
    ModelRouter,
    ModelTask,
    ModelTier,
    OllamaProvider,
    OpenAIProvider,
)


class FakeProvider:
    name = "fake"
    model = "fake-model"

    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail
        self.calls = 0

    async def generate(self, request, *, tier):
        self.calls += 1
        if self.fail:
            raise TimeoutError("slow")
        return ModelResponse(
            provider=self.name,
            model=self.model,
            tier=tier,
            text="ok",
            input_tokens=3,
            output_tokens=2,
        )

    async def generate_structured(self, request, *, tier):
        return await self.generate(request, tier=tier)

    def supports_tools(self):
        return False

    def supports_reasoning(self):
        return False

    def capabilities(self):
        return {"tools": False, "structured_output": True, "reasoning": False}

    async def aclose(self):
        return None


def test_complexity_routes_simple_and_recovery_tasks_to_expected_tiers():
    router = ModelRouter({tier: FakeProvider() for tier in ModelTier})
    assert (
        router.complexity(ModelRequest([], ModelTask.FORMATTING.value)).recommended_model_tier
        == ModelTier.FAST
    )
    assert (
        router.complexity(
            ModelRequest(
                [],
                ModelTask.ITINERARY_PLANNING.value,
                metadata={"constraint_count": 5, "city_count": 3},
            )
        ).recommended_model_tier
        == ModelTier.BALANCED
    )
    assert (
        router.complexity(
            ModelRequest([], ModelTask.DISRUPTION_REPLANNING.value)
        ).recommended_model_tier
        == ModelTier.REASONING
    )


@pytest.mark.asyncio
async def test_router_escalates_after_provider_failure():
    fast = FakeProvider(fail=True)
    balanced = FakeProvider()
    router = ModelRouter({ModelTier.FAST: fast, ModelTier.BALANCED: balanced})

    response = await router.generate(ModelRequest([], ModelTask.FORMATTING.value))

    assert response.model == "fake-model"
    assert response.tier is ModelTier.BALANCED
    assert response.escalation_count == 1
    assert response.escalation_reasons == ["timeout"]
    assert fast.calls == 1 and balanced.calls == 1


class JudgeShape(BaseModel):
    model_config = ConfigDict(extra="forbid")

    score: int = Field(ge=1, le=5)


@pytest.mark.asyncio
async def test_ollama_provider_maps_chat_and_validates_structured_output():
    requests = []

    def respond(request):
        requests.append(request)
        return httpx.Response(
            200,
            json={
                "created_at": "2026-09-13T00:00:00Z",
                "message": {"content": '{"score": 4}'},
                "prompt_eval_count": 11,
                "eval_count": 7,
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        provider = OllamaProvider("llama3.2", base_url="http://ollama.test", client=client)
        response = await provider.generate_structured(
            ModelRequest(
                [("system", "judge"), ("human", "trace")],
                ModelTask.CLASSIFICATION.value,
                response_schema=JudgeShape,
                max_output_tokens=20,
            ),
            tier=ModelTier.FAST,
        )

    assert response.structured_output == JudgeShape(score=4)
    assert response.input_tokens == 11
    assert response.output_tokens == 7
    assert requests[0].url.path == "/api/chat"
    payload = json.loads(requests[0].content)
    assert payload["messages"] == [
        {"role": "system", "content": "judge"},
        {"role": "user", "content": "trace"},
    ]
    assert payload["options"]["num_predict"] == 20


@pytest.mark.asyncio
async def test_ollama_provider_fails_closed_for_invalid_structured_output():
    def respond(request):
        return httpx.Response(200, json={"message": {"content": '{"score": 9}'}})

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        provider = OllamaProvider("llama3.2", client=client)
        response = await provider.generate_structured(
            ModelRequest([], ModelTask.CLASSIFICATION.value, response_schema=JudgeShape),
            tier=ModelTier.FAST,
        )

    assert response.structured_output is None
    assert response.error == "ollama_invalid_structured_output: ValidationError"


@pytest.mark.asyncio
async def test_openai_provider_forwards_low_reasoning_and_usage_metadata():
    calls = []

    class Responses:
        async def create(self, **options):
            calls.append(options)
            return SimpleNamespace(
                id="response-1",
                output_text="ok",
                output=[],
                usage={"input_tokens": 4, "output_tokens": 2},
            )

    provider = OpenAIProvider(SimpleNamespace(responses=Responses()), "gpt-5.6-luna")
    response = await provider.generate(
        ModelRequest(
            [("human", "hello")],
            ModelTask.FORMATTING.value,
            max_output_tokens=2048,
            reasoning_effort="low",
            latency_requirement_ms=100,
        ),
        tier=ModelTier.FAST,
    )

    assert calls[0]["reasoning"] == {"effort": "low"}
    assert calls[0]["max_output_tokens"] == 2048
    assert calls[0]["input"] == [{"role": "user", "content": "hello"}]
    assert response.provider_metadata == {"cost_status": "known", "usage_available": True}
