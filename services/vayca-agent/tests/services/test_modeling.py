from __future__ import annotations

import pytest

from vayca_agent.services.modeling import (
    ModelRequest,
    ModelResponse,
    ModelRouter,
    ModelTask,
    ModelTier,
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
