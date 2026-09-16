"""Focused comparison semantics for immutable Lab scenario versions."""

from copy import deepcopy

from vayca_agent.lab.evaluation import CHECKS
from vayca_agent.lab.scenario import load_reference_bundle
from vayca_agent.services.lab_runs import compare_run_views


def _run(run_id: str, scenario: dict, findings: list[dict] | None) -> dict:
    files = {}
    if findings is not None:
        files["evaluation.json"] = {"status": "completed", "findings": findings}
    return {
        "id": run_id,
        "kind": "replanning",
        "status": "completed",
        "artifacts": {"scenario": scenario, "files": files},
    }


def test_exact_normalized_scenario_compares_only_real_score_changes() -> None:
    scenario = load_reference_bundle().scenario.model_dump(mode="json")
    reordered = deepcopy(scenario)
    reordered["disruption"] = {
        key: reordered["disruption"][key] for key in reversed(list(reordered["disruption"]))
    }
    baseline = _run(
        "baseline",
        scenario,
        [
            {"check_id": "timing_feasibility", "status": "failed"},
            *[
                {"check_id": key, "status": "passed"}
                for key in CHECKS
                if key != "timing_feasibility"
            ],
        ],
    )
    candidate = _run(
        "candidate",
        reordered,
        [
            {"check_id": "timing_feasibility", "status": "passed"},
            *[
                {"check_id": key, "status": "passed"}
                for key in CHECKS
                if key != "timing_feasibility"
            ],
        ],
    )

    comparison = compare_run_views(baseline, candidate)

    assert comparison["comparable"] is True
    assert comparison["reason"] == "exact_scenario_match"
    assert comparison["scores_available"] is True
    assert [finding for finding in comparison["findings"] if finding["change"] != "unchanged"] == [
        {
            "check_id": "timing_feasibility",
            "baseline": "failed",
            "candidate": "passed",
            "change": "improved",
        },
    ]


def test_partial_duplicate_and_unsupported_grades_are_not_score_comparisons():
    scenario = load_reference_bundle().scenario.model_dump(mode="json")
    full = [{"check_id": key, "status": "passed"} for key in CHECKS]
    for findings in (
        [],
        full[:1],
        full + [full[0]],
        [{**f, "status": "unsupported"} for f in full],
    ):
        comparison = compare_run_views(_run("a", scenario, findings), _run("b", scenario, full))
        assert not comparison["comparable"]
        assert not comparison["scores_available"]
        assert comparison["reason"] == "evaluation_unavailable"


def test_missing_evaluation_and_mismatched_scenarios_are_not_comparable() -> None:
    scenario = load_reference_bundle().scenario.model_dump(mode="json")
    missing = compare_run_views(_run("a", scenario, None), _run("b", scenario, []))
    assert missing["comparable"] is False
    assert missing["reason"] == "evaluation_unavailable"
    assert missing["baseline_run_id"] == "a"
    assert missing["candidate_run_id"] == "b"
    assert missing["findings"] == []
    assert missing["scores_available"] is False
    assert missing["baseline_fingerprint"] == missing["candidate_fingerprint"]

    other = deepcopy(scenario)
    other["disruption"]["comparison_only"] = True
    mismatch = compare_run_views(_run("a", scenario, []), _run("b", other, []))
    assert mismatch["comparable"] is False
    assert mismatch["reason"] == "scenario_fingerprint_mismatch"


def test_batch_runs_are_never_presented_as_scenario_comparisons() -> None:
    scenario = load_reference_bundle().scenario.model_dump(mode="json")
    baseline = _run("a", scenario, [])
    candidate = _run("b", scenario, [])
    candidate["kind"] = "batch"

    comparison = compare_run_views(baseline, candidate)

    assert comparison["comparable"] is False
    assert comparison["reason"] == "only_replanning_runs_are_comparable"
