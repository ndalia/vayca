from contextlib import nullcontext
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from vayca_agent.services import agent_lab as agent_lab_module
from vayca_agent.services import evaluation_budget, lab_evidence


def test_dirty_checkout_cannot_supply_immutable_release_evidence(monkeypatch):
    def run(args, **kwargs):
        return SimpleNamespace(
            returncode=0, stdout="a" * 40 if args[1] == "rev-parse" else " M changed.py"
        )

    monkeypatch.setattr(lab_evidence.subprocess, "run", run)
    versions = lab_evidence.release_versions()
    assert versions["commit"] == "a" * 40
    assert versions["immutable"] is False
    assert versions["prompt"]
    assert versions["schema_expected"]


@pytest.mark.asyncio
async def test_calibration_is_bound_to_model_and_prompt_not_a_checkbox(monkeypatch):
    versions = {"prompt": "p1", "rubric": "r1", "policy": "v1"}
    row = SimpleNamespace(
        suite_id="traveler-calibration",
        status="passed",
        model="judge-v1",
        report_json={
            "reviewed_count": 40,
            "versions": versions,
            "dataset_version": "operator-reviewed-v1",
            "dataset_hash": "reviewed-hash",
        },
    )
    monkeypatch.setattr(lab_evidence, "owned_evaluations", AsyncMock(return_value=[row]))
    monkeypatch.setattr(lab_evidence, "release_versions", lambda: versions)
    judge = SimpleNamespace(model="judge-v1")
    assert not await lab_evidence.calibration_accepted(None, uuid4(), None, judge)
    assert await lab_evidence.calibration_accepted(None, uuid4(), uuid4(), judge)
    assert not await lab_evidence.calibration_accepted(
        None, uuid4(), uuid4(), SimpleNamespace(model="judge-v2")
    )
    row.report_json = {**row.report_json, "versions": {**versions, "prompt": "old"}}
    assert not await lab_evidence.calibration_accepted(None, uuid4(), uuid4(), judge)


@pytest.mark.asyncio
async def test_partial_suite_cannot_be_used_for_promotion(monkeypatch):
    row = SimpleNamespace(suite_id="traveler-protected", case_id="one")
    monkeypatch.setattr(lab_evidence, "owned_evaluations", AsyncMock(return_value=[row]))
    lab = SimpleNamespace(
        _session=AsyncMock(return_value=(None, uuid4(), None)),
        _eval_cases=lambda suite: [SimpleNamespace(case_id="one")],
    )
    provider = SimpleNamespace(generate=AsyncMock())
    with pytest.raises(ValueError, match="complete protected and holdout"):
        await lab_evidence.compare(lab, uuid4(), [uuid4()], [uuid4()], uuid4(), provider)
    provider.generate.assert_not_called()


@pytest.mark.asyncio
async def test_unreviewed_calibration_never_calls_a_model():
    lab = SimpleNamespace(_session=AsyncMock(return_value=(None, uuid4(), None)))
    with pytest.raises(ValueError, match="40 operator-reviewed"):
        await lab_evidence.calibrate(lab, uuid4(), [{"reviewed": False}] * 40, "draft", None)


def test_report_metrics_sum_replay_and_judge_cost_and_latency():
    report = SimpleNamespace(
        observations=(
            {"cost": "0.12", "cost_status": "estimated", "latency_ms": 40},
            {"cost": "0.03", "cost_status": "estimated", "latency_ms": 20},
        ),
        quality={
            "estimated_cost": "0.02",
            "cost_status": "estimated",
            "latency_ms": 15,
            "provider": "ollama",
        },
        judge_present=True,
    )

    assert agent_lab_module._report_metrics(report) == {
        "estimated_cost": Decimal("0.17"),
        "cost_status": "estimated",
        "cost_available": True,
        "latency_ms": 75,
    }


def test_report_metrics_exposes_unknown_cost_as_unavailable():
    report = SimpleNamespace(
        observations=({"cost": None, "cost_status": "unavailable", "latency_ms": 40},),
        quality={"estimated_cost": "0.02", "latency_ms": 15, "provider": "ollama"},
        judge_present=True,
    )

    assert agent_lab_module._report_metrics(report) == {
        "estimated_cost": None,
        "cost_status": "unavailable",
        "cost_available": False,
        "latency_ms": 55,
    }


@pytest.mark.asyncio
async def test_unavailable_compare_persists_blocked_candidate_with_full_fixtures(monkeypatch):
    from evals.traveler_quality import JudgeUnavailable

    user_id = uuid4()
    calibration_id = uuid4()
    provider = SimpleNamespace(name="openai", model="judge-model")
    current_versions = {"prompt": "prompt-v1", "rubric": "rubric-v1", "policy": "policy-v1"}
    suite_cases = {
        "traveler-protected": (SimpleNamespace(case_id="protected-1"),),
        "traveler-holdout": (SimpleNamespace(case_id="holdout-1"),),
    }

    def evaluation_row(suite_id, case_id, commit):
        return SimpleNamespace(
            id=uuid4(),
            suite_id=suite_id,
            case_id=case_id,
            candidate_version=commit,
            policy_version="traveler-policy-v1",
            model=provider.model,
            hard_passed=True,
            report_json={
                "case_id": case_id,
                "case_hash": f"hash-{case_id}",
                "policy_version": "traveler-policy-v1",
                "status": "passed",
                "hard_passed": True,
                "hard_checks": [
                    {
                        "rule_id": "invariant",
                        "message": "invariant holds",
                        "evidence": {"observed": True},
                        "passed": True,
                    }
                ],
                "quality": {
                    "scores": {
                        "groundedness": 4,
                        "context_continuity": 4,
                        "clarity": 4,
                        "preference_fit": 4,
                        "actionability": 4,
                        "uncertainty_honesty": 4,
                    },
                    "mean_score": 4.0,
                    "evidence_verified": True,
                },
                "expected": {"final_state": {}},
            },
            provenance={
                "synthetic": True,
                "redaction_status": "synthetic",
                "versions": {
                    **current_versions,
                    "commit": commit,
                    "immutable": True,
                },
            },
        )

    baseline = [
        evaluation_row(suite_id, case.case_id, "b" * 40)
        for suite_id, suite in suite_cases.items()
        for case in suite
    ]
    candidate = [
        evaluation_row(suite_id, case.case_id, "c" * 40)
        for suite_id, suite in suite_cases.items()
        for case in suite
    ]
    calibration = SimpleNamespace(
        id=calibration_id,
        suite_id="traveler-calibration",
        status="passed",
        model=provider.model,
        report_json={
            "status": "passed",
            "reviewed_count": 40,
            "agreement": 0.9,
            "critical_false_negatives": 0,
            "balanced": True,
            "version_binding": True,
            "versions": {
                "model": provider.model,
                **current_versions,
                "dataset_version": "operator-reviewed-v1",
                "dataset_hash": "reviewed-hash",
            },
        },
    )
    rows_by_id = {row.id: row for row in baseline + candidate}
    rows_by_id[calibration_id] = calibration

    async def owned(_lab, _session_id, ids):
        return [rows_by_id[row_id] for row_id in ids]

    async def unavailable(*_args, **_kwargs):
        raise JudgeUnavailable("judge unavailable")

    class FakeSession:
        def __init__(self):
            self.added = None

        def add(self, row):
            self.added = row

        async def flush(self):
            return None

    fake_session = FakeSession()

    class FakeUow:
        def __init__(self):
            self.session = fake_session

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return False

    lab = SimpleNamespace(
        _session=AsyncMock(return_value=(None, user_id, None)),
        _eval_cases=lambda suite_id: suite_cases[suite_id],
        _uow=lambda: FakeUow(),
        coordinator=SimpleNamespace(session_factory=object()),
        eval_budget_limit=lambda: Decimal("1"),
        evaluation_cloud_budget=AsyncMock(return_value={"reserved_usd": "0", "used_usd": "0"}),
    )
    monkeypatch.setattr(lab_evidence, "owned_evaluations", owned)
    monkeypatch.setattr(lab_evidence, "calibration_accepted", AsyncMock(return_value=True))
    monkeypatch.setattr(lab_evidence, "release_versions", lambda: current_versions)
    monkeypatch.setattr(evaluation_budget, "evaluation_budget_scope", lambda *args: nullcontext())
    monkeypatch.setattr("evals.traveler_quality.blind_pairwise", unavailable)

    result = await lab_evidence.compare(
        lab,
        uuid4(),
        [row.id for row in baseline],
        [row.id for row in candidate],
        calibration_id,
        provider,
    )

    assert result["status"] == "blocked"
    assert result["judge_status"] == "unavailable"
    assert result["pairwise"] == []
    assert fake_session.added.evaluation_json["status"] == "blocked"
    assert fake_session.added.evaluation_json["judge_status"] == "unavailable"
