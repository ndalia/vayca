import json
from pathlib import Path

from evals.promotion import (
    CALIBRATION_VERSION_KEYS,
    promotion_gate,
    validate_calibration,
)

VERSIONS = {
    "model": "judge-model",
    "prompt": "prompt-sha",
    "rubric": "traveler-quality-v2",
    "policy": "traveler-policy-v1",
    "dataset_version": "calibration-v1",
    "dataset_hash": "dataset-sha",
}


def _calibration_examples(*, critical_false_negative=False):
    examples = []
    for index in range(40):
        acceptable = index < 20
        predicted = acceptable
        critical = critical_false_negative and index == 20
        if critical:
            predicted = True
        examples.append(
            {
                "case_id": f"calibration-{index:02d}",
                "family": f"calibration-family-{index:02d}",
                "trace": {"reply": f"reviewed response {index}"},
                "reviewed": True,
                "acceptable": acceptable,
                "judge_acceptable": predicted,
                "critical": critical,
                "versions": dict(VERSIONS),
            }
        )
    return examples


def _report(
    case_id,
    suite,
    score,
    *,
    case_hash="same-case",
    status="passed",
    hard_passed=True,
    evidence_verified=True,
):
    scores = {
        "groundedness": score,
        "context_continuity": score,
        "clarity": score,
        "preference_fit": score,
        "actionability": score,
        "uncertainty_honesty": score,
    }
    return {
        "case_id": case_id,
        "suite_id": suite,
        "hard_passed": hard_passed,
        "hard_checks": [
            {
                "rule_id": "fixture",
                "passed": hard_passed,
                "message": "fixture check",
                "evidence": {},
            }
        ],
        "status": status,
        "case_hash": case_hash,
        "policy_version": "traveler-policy-v1",
        "quality": {
            "scores": scores,
            "mean_score": float(score),
            "evidence_verified": evidence_verified,
        },
    }


def test_draft_calibration_fixture_is_explicitly_blocked_until_reviewed():
    fixture = json.loads(
        (
            Path(__file__).parents[2] / "evals" / "calibration" / "traveler_judge_v1_draft.json"
        ).read_text()
    )

    result = validate_calibration(fixture, VERSIONS)

    assert len(fixture) == 40
    assert result["status"] == "blocked"
    assert result["reviewed_count"] == 0


def test_calibration_requires_exact_count_balance_and_version_binding():
    result = validate_calibration(_calibration_examples()[:-1], VERSIONS)
    invalid_versions = dict(VERSIONS)
    invalid_versions.pop("dataset_hash")
    invalid = validate_calibration(_calibration_examples(), invalid_versions)

    assert result["status"] == "blocked"
    assert result["balanced"] is False
    assert invalid["status"] == "blocked"
    assert set(CALIBRATION_VERSION_KEYS) == set(VERSIONS)


def test_calibration_fails_critical_false_negative_even_above_agreement_threshold():
    result = validate_calibration(_calibration_examples(critical_false_negative=True), VERSIONS)

    assert result["status"] == "failed"
    assert result["agreement"] >= 0.85
    assert result["critical_false_negatives"] == 1


def test_promotion_gate_uses_aggregate_quality_and_all_required_gates():
    baseline = [
        _report("protected-1", "traveler-protected", 4),
        _report("holdout-1", "traveler-holdout", 4),
        _report("holdout-2", "traveler-holdout", 4),
    ]
    candidate = [
        _report("protected-1", "traveler-protected", 3),
        _report("holdout-1", "traveler-holdout", 5),
        _report("holdout-2", "traveler-holdout", 5),
    ]
    calibration = validate_calibration(_calibration_examples(), VERSIONS)
    pairwise = [
        {"case_id": report["case_id"], "winner": "candidate", "evidence_verified": True}
        for report in candidate
    ]

    result = promotion_gate(baseline, candidate, pairwise, calibration)

    assert result["status"] == "passed"
    assert result["gates"] == {
        "calibration": True,
        "protected": True,
        "holdout": True,
        "quality": True,
        "pairwise": True,
    }


def test_promotion_rejects_unverified_candidate_but_does_not_require_baseline_pass():
    baseline = [
        _report("protected-1", "traveler-protected", 4, status="failed", hard_passed=False),
        _report("holdout-1", "traveler-holdout", 4, status="failed", hard_passed=False),
    ]
    candidate = [
        _report("protected-1", "traveler-protected", 4),
        _report("holdout-1", "traveler-holdout", 4),
    ]
    calibration = validate_calibration(_calibration_examples(), VERSIONS)
    pairwise = [
        {"case_id": report["case_id"], "winner": "candidate", "evidence_verified": True}
        for report in candidate
    ]

    baseline_failed_result = promotion_gate(baseline, candidate, pairwise, calibration)

    assert baseline_failed_result["status"] == "passed"

    candidate[0]["status"] = "unverified"
    candidate[0]["quality"]["evidence_verified"] = False
    result = promotion_gate(baseline, candidate, pairwise, calibration)

    assert result["status"] == "failed"
    assert result["gates"]["quality"] is False
    assert result["gates"]["protected"] is False
