import pytest

from vayca_agent.services.modeling import ModelResponse, ModelRouter, ModelTier
from vayca_agent.services.planning_extraction import (
    PlanningAnswer,
    PlanningExtraction,
    extract_planning_answers,
)


class PlanningProvider:
    name = "fake-planning"
    model = "fake-planning"

    def __init__(self, output=None, *, fail=False):
        self.output = output
        self.fail = fail
        self.calls = []

    async def generate_structured(self, request, *, tier):
        self.calls.append(request)
        if self.fail:
            raise TimeoutError("model unavailable")
        return ModelResponse(
            provider=self.name,
            model=self.model,
            tier=tier,
            structured_output=self.output,
        )


class Coordinator:
    def __init__(self, provider):
        self.model_router = ModelRouter({ModelTier.FAST: provider})


@pytest.mark.asyncio
async def test_multi_answer_message_keeps_exact_evidence_and_validates_values():
    provider = PlanningProvider(
        PlanningExtraction(
            intent="answer",
            answers=[
                PlanningAnswer(
                    key="food_preferences",
                    value="local vegetarian food",
                    evidence="local vegetarian food",
                    confidence=0.96,
                ),
                PlanningAnswer(
                    key="vegetarian_scope",
                    value="good vegetarian options",
                    evidence="vegetarian food",
                    confidence=0.94,
                ),
                PlanningAnswer(
                    key="local_cuisine",
                    value="local cuisine",
                    evidence="local vegetarian food",
                    confidence=0.93,
                ),
            ],
        )
    )
    result = await extract_planning_answers(
        Coordinator(provider),
        "I like markets and museums, want local vegetarian food, "
        "and prefer one neighborhood at a time.",
        destination="Paris",
        existing={},
    )
    assert result.answers["interests"] == ["culture", "food"]
    assert result.answers["food_preferences"] == "local vegetarian food"
    assert result.answers["vegetarian_scope"] == "options"
    assert result.answers["local_cuisine"] == "local"
    assert len(provider.calls) == 1
    assert provider.calls[0].metadata["prompt_version"] == "planning-extraction-v1"
    assert "one neighborhood" in provider.calls[0].messages[1][1]


@pytest.mark.asyncio
async def test_invented_or_low_confidence_model_evidence_is_ignored():
    provider = PlanningProvider(
        PlanningExtraction(
            intent="answer",
            answers=[
                PlanningAnswer(
                    key="food_preferences",
                    value="vegan",
                    evidence="this phrase is absent",
                    confidence=0.99,
                ),
                PlanningAnswer(
                    key="walking_style",
                    value="one walkable cluster",
                    evidence="museums",
                    confidence=0.4,
                ),
            ],
        )
    )
    result = await extract_planning_answers(
        Coordinator(provider),
        "I like museums and local food.",
        destination="Paris",
        existing={},
    )
    assert result.answers == {
        "interests": ["culture", "food"],
        "local_cuisine": "local",
    }
    assert result.ambiguous == ("walking_style",)


@pytest.mark.asyncio
async def test_model_failure_returns_deterministic_answers_and_negations_do_not_leak():
    provider = PlanningProvider(fail=True)
    result = await extract_planning_answers(
        Coordinator(provider),
        "I like museums and local food.",
        destination="Paris",
        existing={},
    )
    assert result.answers["interests"] == ["culture", "food"]
    assert len(provider.calls) == 1
    negative = await extract_planning_answers(
        Coordinator(provider),
        "I don't like museums.",
        destination="Paris",
        existing={},
    )
    assert negative.answers == {}
    assert len(provider.calls) == 1


@pytest.mark.asyncio
async def test_mock_extraction_never_calls_the_model_for_unresolved_free_text():
    provider = PlanningProvider(
        PlanningExtraction(
            intent="answer",
            answers=[
                PlanningAnswer(
                    key="shopping_interests",
                    value="shopping",
                    evidence="No shopping planned",
                    confidence=0.99,
                )
            ],
        )
    )
    result = await extract_planning_answers(
        Coordinator(provider),
        "I like museums, and no shopping planned",
        destination="Paris",
        existing={},
        allow_model=False,
    )
    assert result.used_model is False
    assert result.answers == {"interests": ["culture"]}
    assert provider.calls == []


def test_deterministic_extraction_does_not_apply_a_button_answer_to_other_questions():
    from vayca_agent.services.planning_extraction import _deterministic

    assert _deterministic("packed", "Paris", {"famous_share": 0.5}) == {"stops_per_day": 5}


def test_newer_explicit_style_can_replace_an_older_answer():
    from vayca_agent.services.planning_extraction import _deterministic

    assert (
        _deterministic("I prefer spread out stops", "Paris", {"walking_style": "clustered"})[
            "walking_style"
        ]
        == "spread"
    )
