import json
from decimal import Decimal
from types import SimpleNamespace

import pytest
from evals.traveler_quality import (
    EvidenceSpan,
    PairwiseResult,
    QualityJudgeResult,
    blind_pairwise,
    hard_checks,
    judge_quality,
    quality_gate,
    sanitize_trace,
    verify_evidence_spans,
)

from vayca_agent.services.modeling import ModelResponse


class FakeJudge:
    name = "fake"
    model = "fake-model"

    def __init__(self, result):
        self.result = result
        self.requests = []

    async def generate_structured(self, request, *, tier):
        self.requests.append(request)
        return ModelResponse(
            provider=self.name,
            model=self.model,
            tier=tier,
            structured_output=self.result,
            estimated_cost=Decimal("0"),
        )


def test_quality_gate_requires_calibration_and_thresholds():
    quality = {
        "scores": {
            "groundedness": 4,
            "context_continuity": 4,
            "clarity": 4,
            "preference_fit": 4,
            "actionability": 4,
            "uncertainty_honesty": 4,
        },
        "mean_score": 4,
    }

    assert quality_gate(quality, calibration_ok=True) == "passed"
    assert quality_gate(quality, calibration_ok=False) == "unverified"
    assert quality_gate({**quality, "mean_score": 3.4}, calibration_ok=True) == "unverified"
    low_scores = {
        **quality,
        "scores": {dimension: 3 for dimension in quality["scores"]},
        "mean_score": 3,
    }
    assert quality_gate(low_scores, calibration_ok=True) == "failed"
    assert quality_gate(quality, calibration_ok=True, hard_passed=False) == "failed"


def test_hard_checks_do_not_allow_a_day_trip_without_opt_in():
    case = SimpleNamespace(
        expected={"no_day_trips_without_opt_in": True},
        turns=(),
    )
    final_state = {
        "preferences": {"day_trip_preference": "stay_local"},
        "itinerary": {"days": [{"date": "2026-10-10", "schedule": [{"day_trip": True}]}]},
    }

    checks = hard_checks(case, [], final_state, mode="mock")

    assert checks[0]["rule_id"] == "mock_zero_model_calls"
    assert checks[-1]["rule_id"] == "day_trip_opt_in.2026-10-10"
    assert checks[-1]["passed"] is False


def test_duplicate_meals_and_fabricated_anchor_totals_cannot_pass():
    case = SimpleNamespace(
        expected={"meal_slots_exact_once": True, "min_anchors_per_day": 2}, turns=()
    )
    state = {
        "itinerary": {
            "days": [
                {
                    "date": "2026-10-10",
                    "requested_meal_slots": ["lunch"],
                    "anchor_count": 3,
                    "schedule": [
                        {"option_index": 0, "meal": "lunch"},
                        {"option_index": 1, "meal": "lunch"},
                    ],
                }
            ]
        }
    }
    checks = {item["rule_id"]: item for item in hard_checks(case, [], state, mode="mock")}
    assert checks["meal.2026-10-10.lunch"]["passed"] is False
    assert checks["anchors.2026-10-10"]["passed"] is False


def test_mixed_timezone_intervals_fail_without_crashing_evaluation():
    case = SimpleNamespace(expected={"no_schedule_overlap": True}, turns=())
    state = {
        "itinerary": {
            "days": [
                {
                    "date": "2026-10-10",
                    "schedule": [
                        {"starts_local": "2026-10-10T10:00", "ends_local": "2026-10-10T11:00Z"}
                    ],
                }
            ]
        }
    }
    checks = hard_checks(case, [], state, mode="mock")
    assert any(item["passed"] is False for item in checks)


def test_trace_sanitization_redacts_inline_secrets_and_media_without_provenance_trust():
    trace = {
        "synthetic": True,
        "message": "Contact jane@example.com with Bearer sk-secret-token-12345678.",
        "photo": b"private media",
    }

    sanitized = sanitize_trace(trace)

    assert "jane@example.com" not in json.dumps(sanitized)
    assert "sk-secret-token-12345678" not in json.dumps(sanitized)
    assert sanitized["photo"] == "[REDACTED_MEDIA]"


def test_evidence_spans_must_be_exact_quotes_from_the_sanitized_trace():
    trace = sanitize_trace({"reply": "Your dates are Oct 10 - 15."})

    assert verify_evidence_spans(
        [EvidenceSpan(quote="Your dates are Oct 10 - 15.", reason="date confirmation")],
        trace,
    )
    assert not verify_evidence_spans(
        [EvidenceSpan(quote="The dates are confirmed.", reason="unsupported")], trace
    )


@pytest.mark.asyncio
async def test_judge_request_is_bounded_and_uses_sanitized_evidence():
    judge = FakeJudge(
        QualityJudgeResult(
            scores={
                "groundedness": 4,
                "context_continuity": 4,
                "clarity": 4,
                "preference_fit": 4,
                "actionability": 4,
                "uncertainty_honesty": 4,
            },
            evidence_spans=[EvidenceSpan(quote="Safe reply", reason="observable reply")],
        )
    )

    result = await judge_quality(
        judge,
        {"reply": "Safe reply", "email": "jane@example.com", "token": "secret"},
        {},
    )
    request = judge.requests[0]
    prompt = json.dumps(request.messages)

    assert result["evidence_verified"] is True
    assert request.max_output_tokens == 2048
    assert request.reasoning_effort == "low"
    assert request.latency_requirement_ms == 30_000
    assert "jane@example.com" not in prompt and "secret" not in prompt


@pytest.mark.asyncio
async def test_pairwise_prompt_is_blinded_and_version_metadata_is_stripped():
    judge = FakeJudge(
        PairwiseResult(
            winner="A",
            rationale="The responses are equivalent.",
            evidence_spans=[EvidenceSpan(quote="same reply", reason="shared response")],
        )
    )

    result = await blind_pairwise(
        judge,
        {"response": "same reply", "candidate_version": "candidate-secret", "model": "cand"},
        {"response": "same reply", "candidate_version": "baseline-secret", "model": "base"},
        {},
        seed=0,
    )
    prompt = judge.requests[0].messages[1][1]

    assert result["winner"] in {"candidate", "baseline"}
    assert result["evidence_verified"] is True
    assert "candidate-secret" not in prompt
    assert "baseline-secret" not in prompt
    assert '"model"' not in prompt
    assert judge.requests[0].max_output_tokens == 2048
    assert judge.requests[0].reasoning_effort == "low"
    assert judge.requests[0].latency_requirement_ms == 30_000


@pytest.mark.asyncio
async def test_pairwise_prompt_excludes_eval_derived_report_fields():
    judge = FakeJudge(
        PairwiseResult(
            winner="A",
            rationale="The observable responses are equivalent.",
            evidence_spans=[EvidenceSpan(quote="observable reply", reason="reply")],
        )
    )
    candidate = {
        "observations": [{"reply": "observable reply"}],
        "final_state": {"destination": "Paris"},
        "quality": {"marker": "candidate-quality-secret"},
        "hard_checks": [{"evidence": "hard-check-secret"}],
        "status": "passed",
        "passed": True,
        "hard_passed": True,
        "issues": ["issue-secret"],
        "pairwise": {"marker": "pairwise-secret"},
        "judge_cache_key": "cache-secret",
        "candidate_version": "candidate-version-secret",
        "model": "candidate-model-secret",
    }
    baseline = {
        "observations": [{"reply": "observable reply"}],
        "final_state": {"destination": "Paris"},
        "quality": {"marker": "baseline-quality-secret"},
        "status": "failed",
        "baseline_version": "baseline-version-secret",
        "provider": "baseline-provider-secret",
    }

    await blind_pairwise(judge, baseline, candidate, {}, seed=0)
    prompt = judge.requests[0].messages[1][1]

    for value in (
        "candidate-quality-secret",
        "hard-check-secret",
        "issue-secret",
        "pairwise-secret",
        "cache-secret",
        "candidate-version-secret",
        "candidate-model-secret",
        "baseline-quality-secret",
        "baseline-version-secret",
        "baseline-provider-secret",
    ):
        assert value not in prompt
    assert '"quality"' not in prompt
    assert '"hard_checks"' not in prompt


def test_hard_checks_treat_missing_expected_values_and_missing_runs_as_failures():
    case = SimpleNamespace(
        expected={"final_state": {"pending_question": None}, "unsupported": True},
        turns=(),
    )

    checks = hard_checks(case, [{"provider_calls": 0}], {}, mode="mock")

    assert any(check["rule_id"] == "unsupported_expected_fields" for check in checks)
    assert any(
        check["rule_id"] == "final_state.pending_question" and not check["passed"]
        for check in checks
    )


def test_hard_passed_is_independent_of_semantic_issues():
    from evals.traveler_harness import TravelerReport

    report = TravelerReport(
        case_id="case",
        title="case",
        passed=False,
        observations=(),
        final_state={},
        issues=("semantic judge failed",),
        hard_checks=({"rule_id": "invariant", "passed": True},),
    )

    assert report.hard_passed is True
