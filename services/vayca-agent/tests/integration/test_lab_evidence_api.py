"""Agent Lab API wiring and real promotion-boundary contracts."""

from __future__ import annotations

import os
from types import SimpleNamespace
from uuid import UUID

import httpx
import pytest
from tests.integration.test_postgres_persistence import engine  # noqa: F401

from vayca_agent.db.models import ImprovementCandidate
from vayca_agent.db.session import create_session_factory
from vayca_agent.main import create_app
from vayca_agent.services import agent_lab as agent_lab_module
from vayca_agent.services import lab_evidence
from vayca_agent.services.agent_lab import LAB_TENANT_ID, AgentLab
from vayca_agent.services.coordinator import ApplicationCoordinator
from vayca_agent.services.inbox import process
from vayca_agent.services.runtime import Runtime

SESSION_ID = UUID("33333333-3333-3333-3333-333333333333")
BASELINE_ID = UUID("44444444-4444-4444-4444-444444444444")
CANDIDATE_ID = UUID("55555555-5555-5555-5555-555555555555")
COMMIT = "a" * 40
ROLLBACK_COMMIT = "b" * 40


class _PersistenceStub:
    def _unit_of_work(self):
        return None


class _Provider:
    name = "fake"
    model = "fake-model"

    def __init__(self) -> None:
        self.closed = False

    async def aclose(self) -> None:
        self.closed = True


class _FakeLab:
    calls: list[tuple[str, object]] = []
    judge_providers: list[_Provider] = []

    def __init__(self, _coordinator, **_kwargs) -> None:
        pass

    async def evaluate(self, **kwargs):
        self.calls.append(("evaluate", kwargs))
        return {
            "status": "passed",
            "suite_id": kwargs["suite_id"],
            "evaluations": [{"case_id": "case-1", "status": "passed", "hard_passed": True}],
        }

    async def history(self, session_id, *, offset=0):
        self.calls.append(("history", (session_id, offset)))
        return {
            "session_id": str(session_id),
            "offset": offset,
            "limit": 100,
            "has_more": False,
            "next_offset": None,
            "candidates_limit": 100,
            "candidates_has_more": False,
            "evaluations": [],
            "candidates": [],
        }

    def judge_provider(self):
        provider = _Provider()
        self.calls.append(("judge_provider", None))
        self.__class__.judge_providers.append(provider)
        return provider

    async def regression(self, *args):
        self.calls.append(("regression", args))
        return {"candidate_id": str(CANDIDATE_ID), "status": "accepted_case"}

    async def record_release(
        self,
        candidate_id,
        *,
        session_id,
        status,
        commit,
        review_url,
        deployment_url=None,
        rollback_commit=None,
    ):
        self.calls.append(
            (
                "release",
                {
                    "candidate_id": candidate_id,
                    "session_id": session_id,
                    "status": status,
                    "commit": commit,
                    "review_url": review_url,
                    "deployment_url": deployment_url,
                    "rollback_commit": rollback_commit,
                },
            )
        )
        return {
            "candidate_id": str(candidate_id),
            "status": status,
            "evidence": {"operator_attested": True},
            "deployment_performed": False,
        }


def _auth() -> tuple[str, str]:
    return "operator", "secret"


@pytest.fixture
def lab_app(monkeypatch):
    _FakeLab.calls.clear()
    _FakeLab.judge_providers.clear()
    monkeypatch.setattr(agent_lab_module, "AgentLab", _FakeLab)
    settings = SimpleNamespace(
        app_env="test",
        admin_username="operator",
        admin_password="secret",
        agent_lab_enabled=True,
        request_max_in_flight=20,
    )
    return create_app(settings=settings, coordinator=_PersistenceStub())


@pytest.mark.asyncio
async def test_lab_evidence_routes_forward_contracts_and_close_judges(lab_app, monkeypatch):
    calibration_calls = []
    comparison_calls = []

    async def calibrate(lab, session_id, examples, dataset_version, *, provider):
        calibration_calls.append((lab, session_id, examples, dataset_version, provider))
        return {"status": "passed"}

    async def compare(lab, session_id, baseline_ids, candidate_ids, calibration_id, provider):
        comparison_calls.append(
            (lab, session_id, baseline_ids, candidate_ids, calibration_id, provider)
        )
        return {"status": "passed"}

    monkeypatch.setattr(lab_evidence, "calibrate", calibrate)
    monkeypatch.setattr(lab_evidence, "compare", compare)
    examples = [{"case_id": str(index)} for index in range(40)]

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=lab_app), base_url="http://test"
    ) as client:
        unauthenticated = await client.get(
            "/v1/admin/lab/history", params={"session_id": SESSION_ID}
        )
        assert unauthenticated.status_code == 401
        evaluation = await client.post(
            "/v1/admin/lab/evaluations",
            auth=_auth(),
            json={
                "suite_id": "traveler-protected",
                "mode": "mock",
                "case_ids": ["case-1"],
                "session_id": str(SESSION_ID),
                "calibration_ok": True,
                "execution_mode": "mock",
                "judge_mode": "none",
                "purpose": "regression",
                "calibration_id": str(BASELINE_ID),
            },
        )
        history = await client.get(
            "/v1/admin/lab/history", auth=_auth(), params={"session_id": str(SESSION_ID)}
        )
        history_page = await client.get(
            "/v1/admin/lab/history",
            auth=_auth(),
            params={"session_id": str(SESSION_ID), "offset": 100},
        )
        invalid_history_page = await client.get(
            "/v1/admin/lab/history",
            auth=_auth(),
            params={"session_id": str(SESSION_ID), "offset": -1},
        )
        calibration = await client.post(
            "/v1/admin/lab/calibration",
            auth=_auth(),
            json={
                "session_id": str(SESSION_ID),
                "examples": examples,
                "dataset_version": "calibration-v1",
            },
        )
        comparison = await client.post(
            "/v1/admin/lab/comparison",
            auth=_auth(),
            json={
                "session_id": str(SESSION_ID),
                "baseline_ids": [str(BASELINE_ID)],
                "candidate_ids": [str(CANDIDATE_ID)],
                "calibration_id": str(BASELINE_ID),
            },
        )
        regression = await client.post(
            "/v1/admin/lab/regression",
            auth=_auth(),
            json={
                "session_id": str(SESSION_ID),
                "expected": {"destination": "Paris"},
                "reviewed": True,
                "note": "reviewed case",
            },
        )
        release = await client.post(
            f"/v1/admin/lab/candidates/{CANDIDATE_ID}/release",
            auth=_auth(),
            json={
                "session_id": str(SESSION_ID),
                "status": "deployed",
                "commit": COMMIT,
                "review_url": "https://review.example/pr/1",
                "deployment_url": "https://deploy.example/v1",
                "rollback_commit": ROLLBACK_COMMIT,
            },
        )

    assert evaluation.status_code == 201
    assert history.status_code == 200
    assert history.json()["session_id"] == str(SESSION_ID)
    assert history.json()["offset"] == 0
    assert history_page.status_code == 200
    assert history_page.json()["offset"] == 100
    assert invalid_history_page.status_code == 422
    assert calibration.status_code == 201
    assert comparison.status_code == 201
    assert regression.status_code == 201
    assert release.status_code == 200
    assert release.json()["evidence"]["operator_attested"] is True
    evaluate_call = next(value for name, value in _FakeLab.calls if name == "evaluate")
    assert evaluate_call["execution_mode"] == "mock"
    assert evaluate_call["judge_mode"] == "none"
    assert evaluate_call["purpose"] == "regression"
    assert evaluate_call["calibration_id"] == BASELINE_ID
    history_calls = [value for name, value in _FakeLab.calls if name == "history"]
    assert history_calls == [(SESSION_ID, 0), (SESSION_ID, 100)]
    assert calibration_calls[0][1:] == (
        SESSION_ID,
        examples,
        "calibration-v1",
        calibration_calls[0][-1],
    )
    assert comparison_calls[0][1:] == (
        SESSION_ID,
        [BASELINE_ID],
        [CANDIDATE_ID],
        BASELINE_ID,
        comparison_calls[0][-1],
    )
    assert all(provider.closed for provider in _FakeLab.judge_providers)
    release_call = next(value for name, value in _FakeLab.calls if name == "release")
    assert release_call == {
        "candidate_id": CANDIDATE_ID,
        "session_id": SESSION_ID,
        "status": "deployed",
        "commit": COMMIT,
        "review_url": "https://review.example/pr/1",
        "deployment_url": "https://deploy.example/v1",
        "rollback_commit": ROLLBACK_COMMIT,
    }


@pytest.mark.asyncio
async def test_evaluation_budget_exceeded_is_429(lab_app, monkeypatch):
    from vayca_agent.services.evaluation_budget import EvaluationBudgetExceeded

    async def blocked(self, **_kwargs):
        raise EvaluationBudgetExceeded("evaluation budget is exhausted")

    monkeypatch.setattr(_FakeLab, "evaluate", blocked)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=lab_app), base_url="http://test"
    ) as client:
        response = await client.post(
            "/v1/admin/lab/evaluations",
            auth=_auth(),
            json={"mode": "mock", "execution_mode": "mock", "judge_mode": "none"},
        )
    assert response.status_code == 429
    assert response.headers["retry-after"] == "3600"


async def _session_run(lab, runtime, text="Plan my trip") -> tuple[UUID, UUID]:
    session_id = UUID((await lab.create_session())["session_id"])
    queued = await lab.send_message(session_id, text)
    assert await process(runtime, LAB_TENANT_ID, UUID(queued["work_id"])) == "completed"
    view = await lab.view(session_id)
    return session_id, UUID(view["runs"][-1]["run_id"])


@pytest.mark.asyncio
@pytest.mark.skipif(
    not os.environ.get("TEST_DATABASE_URL"),
    reason="TEST_DATABASE_URL is required for Agent Lab contract tests",
)
async def test_real_agent_lab_does_not_let_calibration_checkbox_bypass_evidence(
    engine,  # noqa: F811
    monkeypatch,
):
    from evals import traveler_harness

    factory = create_session_factory(engine)
    runtime = Runtime(ApplicationCoordinator(factory), graph=None)
    lab = AgentLab(runtime)
    session_id = UUID((await lab.create_session())["session_id"])
    case = SimpleNamespace(case_id="case-1", title="case", tags=(), turns=(), expected={})
    observed = {}

    class Report:
        case_id = "case-1"
        status = "passed"
        quality = None

        @property
        def hard_passed(self):
            return True

        def as_dict(self):
            return {"case_id": self.case_id, "hard_passed": self.hard_passed}

    async def replay(*_args, **kwargs):
        observed["calibration_ok"] = kwargs["calibration_ok"]
        return (Report(),)

    monkeypatch.setattr(traveler_harness, "replay_traveler_cases", replay)
    monkeypatch.setattr(
        AgentLab,
        "_eval_cases",
        staticmethod(lambda _suite_id="traveler-protected": (case,)),
    )
    monkeypatch.setattr(
        lab_evidence,
        "release_versions",
        lambda: {
            "commit": COMMIT,
            "immutable": True,
            "prompt": "prompt",
            "rubric": "rubric",
            "policy": "traveler-policy-v1",
        },
    )

    result = await lab.evaluate(
        mode="mock",
        session_id=session_id,
        calibration_ok=True,
        execution_mode="mock",
        judge_mode="none",
    )
    assert result["status"] == "passed"
    assert observed["calibration_ok"] is False


@pytest.mark.asyncio
@pytest.mark.skipif(
    not os.environ.get("TEST_DATABASE_URL"),
    reason="TEST_DATABASE_URL is required for Agent Lab contract tests",
)
async def test_real_history_is_scoped_to_the_parent_session(engine):  # noqa: F811
    factory = create_session_factory(engine)
    runtime = Runtime(ApplicationCoordinator(factory), graph=None)
    lab = AgentLab(runtime)
    first_session, first_run = await _session_run(lab, runtime)
    second_session, second_run = await _session_run(lab, runtime)
    first_feedback = await lab.feedback(
        first_session, run_id=first_run, helpful=False, correction="review first"
    )
    second_feedback = await lab.feedback(
        second_session, run_id=second_run, helpful=False, correction="review second"
    )

    history = await lab.history(first_session)
    candidate_ids = {item["candidate_id"] for item in history["candidates"]}
    assert first_feedback["candidate_id"] in candidate_ids
    assert second_feedback["candidate_id"] not in candidate_ids


@pytest.mark.asyncio
@pytest.mark.skipif(
    not os.environ.get("TEST_DATABASE_URL"),
    reason="TEST_DATABASE_URL is required for Agent Lab contract tests",
)
async def test_feedback_draft_requires_reviewed_expected_behavior_before_approval(
    engine,  # noqa: F811
):
    factory = create_session_factory(engine)
    runtime = Runtime(ApplicationCoordinator(factory), graph=None)
    lab = AgentLab(runtime)
    session_id, run_id = await _session_run(lab, runtime)
    feedback = await lab.feedback(
        session_id, run_id=run_id, helpful=False, correction="needs a correction"
    )

    with pytest.raises(ValueError, match="expected"):
        await lab.decide_candidate(
            UUID(feedback["candidate_id"]), session_id=session_id, approved=True, note=""
        )


@pytest.mark.asyncio
@pytest.mark.skipif(
    not os.environ.get("TEST_DATABASE_URL"),
    reason="TEST_DATABASE_URL is required for Agent Lab contract tests",
)
async def test_real_release_rejects_deployed_before_merged(engine):  # noqa: F811
    factory = create_session_factory(engine)
    runtime = Runtime(ApplicationCoordinator(factory), graph=None)
    lab = AgentLab(runtime)
    session_id = UUID((await lab.create_session())["session_id"])
    user_id = lab._user_id(session_id)
    async with runtime.coordinator._unit_of_work() as uow:
        candidate = ImprovementCandidate(
            tenant_id=LAB_TENANT_ID,
            created_by_user_id=user_id,
            case_id="case-1",
            candidate_type="code_change",
            title="Candidate",
            status="approved_candidate",
            patch_json={"commit": COMMIT},
            evaluation_json={"status": "passed", "gates": {"hard_checks": True}},
        )
        uow.session.add(candidate)
        await uow.session.flush()
        candidate_id = candidate.id

    with pytest.raises(ValueError, match="merged"):
        await lab.record_release(
            candidate_id,
            session_id=session_id,
            status="deployed",
            commit=COMMIT,
            review_url="https://review.example/pr/1",
            deployment_url="https://deploy.example/v1",
            rollback_commit=ROLLBACK_COMMIT,
        )
