from types import SimpleNamespace

from evals.traveler_quality import hard_checks, quality_gate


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
    assert quality_gate({**quality, "mean_score": 3.4}, calibration_ok=True) == "failed"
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
