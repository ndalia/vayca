from copy import deepcopy

import pytest
from pydantic import ValidationError

from vayca_agent.lab.advisor import advice_evidence, recommend_evals, validate_advice


def sample_run():
    return {
        "id": "run-1",
        "status": "completed",
        "configuration": {"secret": "never-export"},
        "artifacts": {
            "scenario": {"family_id": "delayed_arrival_family_v1"},
            "files": {
                "evaluation.json": {
                    "findings": [
                        {"check_id": "timing_feasibility", "status": "failed"},
                        {"check_id": "authorization", "status": "failed", "critical": True},
                        {"check_id": "evidence_support", "status": "passed"},
                    ]
                }
            },
        },
    }


def test_advice_is_grounded_deterministic_review_only_and_does_not_mutate_run():
    run = sample_run()
    original = deepcopy(run)
    advice = recommend_evals(run)
    assert advice == recommend_evals(run)
    assert advice["source"] == "deterministic_rules"
    assert "unauthorized" in advice["recommendations"][0]["title"]
    assert all(item["review_required"] for item in advice["recommendations"])
    assert all(
        ref in advice_evidence(run)
        for item in advice["recommendations"]
        for ref in item["evidence_refs"]
    )
    assert "never-export" not in str(advice) + str(advice_evidence(run))
    assert run == original


def test_future_agent_advice_contract_rejects_fabrication_wrong_run_and_auto_apply():
    run = sample_run()
    advice = recommend_evals(run)
    advice["source"] = "agent_proposal"
    assert validate_advice(advice, run).source == "agent_proposal"
    advice["run_id"] = "other-run"
    with pytest.raises(ValueError, match="different run"):
        validate_advice(advice, run)
    advice["run_id"] = run["id"]
    advice["recommendations"][0]["evidence_refs"] = ["fabricated"]
    with pytest.raises(ValueError, match="absent"):
        validate_advice(advice, run)
    advice = recommend_evals(run)
    advice["recommendations"][0]["review_required"] = False
    with pytest.raises(ValidationError):
        validate_advice(advice, run)


@pytest.mark.parametrize("status", ["failed", "timeout", "skipped", "running", "invalid_fixture"])
def test_incomplete_run_is_not_a_quality_result(status):
    advice = recommend_evals({"id": "run-2", "status": status})
    assert advice["recommendations"][0]["id"] == "execution-status"


def test_batch_failures_are_run_scoped_and_deduplicated():
    run = sample_run()
    files = run["artifacts"]["files"]
    evaluation = files.pop("evaluation.json")
    files["runs/case-1/evaluation.json"] = evaluation
    files["runs/case-2/evaluation.json"] = evaluation
    advice = recommend_evals(run)
    assert (
        len([item for item in advice["recommendations"] if item["id"].startswith("finding")]) == 2
    )
    assert "runs/case-1" in advice["recommendations"][0]["evidence_refs"][0]


def test_success_without_known_coverage_does_not_invent_a_gap():
    assert recommend_evals({"id": "run-3", "status": "completed"})["recommendations"] == []


def test_planning_advice_does_not_claim_agent_failed_or_offer_repair_fixture():
    advice = recommend_evals({"id": "run-4", "status": "completed", "kind": "planning"})
    assert advice["recommendations"][0]["id"] == "planning-coverage"
    assert advice["recommendations"][0]["target_family_id"] is None
