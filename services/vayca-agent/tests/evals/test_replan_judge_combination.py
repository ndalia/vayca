import pytest
from evals.replan_evaluation import generate_replan_scenarios, judge_replan_case

from evals import traveler_quality


@pytest.mark.asyncio
async def test_beautiful_judge_language_cannot_clear_hard_failure(monkeypatch):
    async def perfect_judge(*args):
        return {"mean_score": 5, "overall_summary": "Wonderful itinerary", "findings": []}

    monkeypatch.setattr(traveler_quality, "judge_quality", perfect_judge)
    case = next(
        row for row in generate_replan_scenarios() if row.context["kind"] == "closed_attraction"
    )
    result = await judge_replan_case(object(), case)
    assert result["hard_constraint_pass"] is False
    assert result["score"] == 0
    assert result["judge_metrics"]["mean_score"] == 5
    assert result["deterministic_metrics"]
    assert "Hard deterministic failures" in result["textual_feedback"]


@pytest.mark.asyncio
async def test_unavailable_judge_remains_unverified_and_hides_provider_error(monkeypatch):
    async def unavailable(*args):
        raise traveler_quality.JudgeUnavailable("private-provider-error")

    monkeypatch.setattr(traveler_quality, "judge_quality", unavailable)
    result = await judge_replan_case(object(), generate_replan_scenarios()[0])
    assert result["status"] == "unverified"
    assert result["judge_metrics"] is None
    assert "private-provider-error" not in result["textual_feedback"]
