"""Golden multi-turn traveler conversations on the durable private intake path."""

import json
from pathlib import Path
from uuid import UUID

import httpx
import pytest
from evals.traveler_harness import load_traveler_cases, replay_traveler_case
from tests.integration.test_postgres_persistence import engine, pytestmark  # noqa: F401

from vayca_agent.api.dependencies import AppContainer
from vayca_agent.config import Settings
from vayca_agent.db.session import create_session_factory
from vayca_agent.main import create_app
from vayca_agent.services.agent_lab import LAB_TENANT_ID, AgentLab
from vayca_agent.services.coordinator import ApplicationCoordinator
from vayca_agent.services.inbox import process
from vayca_agent.services.runtime import Runtime

_EVALS_DIR = Path(__file__).parents[2] / "evals"
_TRAVELER_CASES = [
    (suite_id, case)
    for suite_id, filename in (
        ("traveler-protected", "traveler_golden.json"),
        ("traveler-holdout", "traveler_holdout.json"),
    )
    for case in load_traveler_cases(_EVALS_DIR / filename)
]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("suite_id", "case"),
    _TRAVELER_CASES,
    ids=[case.case_id for _, case in _TRAVELER_CASES],
)
async def test_golden_traveler_conversation(suite_id, case, engine):  # noqa: F811
    runtime = Runtime(
        ApplicationCoordinator(create_session_factory(engine)),
        graph=None,
    )

    report = await replay_traveler_case(runtime, case)

    assert report.passed, json.dumps(report.as_dict(), indent=2, default=str)
    assert report.suite_id == suite_id
    for observation in report.observations:
        if observation.get("idempotent_replay"):
            assert observation["cost"] == "0"
            assert observation["cost_status"] != "unavailable"
            assert observation["route_decision"]["handler"] == "no_dispatch"


@pytest.mark.asyncio
async def test_protected_traveler_api_worker_journey(engine):  # noqa: F811
    factory = create_session_factory(engine)
    runtime = Runtime(ApplicationCoordinator(factory), graph=None)
    settings = Settings(
        _env_file=None,
        app_env="test",
        admin_username="operator",
        admin_password="secret",
        agent_lab_enabled=True,
        eval_judge_model="none",
    )
    runtime.settings = settings
    app = create_app(
        settings=settings,
        container=AppContainer(settings=settings, coordinator=runtime),
    )

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        suites = await client.get("/v1/admin/lab/suites", auth=("operator", "secret"))
        assert suites.status_code == 200
        suite_payload = suites.json()
        assert suite_payload["versions"]["schema_expected"]
        protected = next(
            suite for suite in suite_payload["suites"] if suite["suite_id"] == "traveler-protected"
        )
        assert protected["case_count"] == len(load_traveler_cases())

        created = await client.post(
            "/v1/admin/lab/sessions",
            auth=("operator", "secret"),
            json={"mode": "mock"},
        )
        assert created.status_code == 201
        session_id = created.json()["session_id"]

        for text in ("Plan my trip", "Paris", "October 1-7, 2026"):
            accepted = await client.post(
                f"/v1/admin/lab/sessions/{session_id}/messages",
                auth=("operator", "secret"),
                json={"text": text},
            )
            assert accepted.status_code == 202
            work_id = UUID(accepted.json()["work_id"])
            assert await process(runtime, LAB_TENANT_ID, work_id) == "completed"
            job = await client.get(
                f"/v1/admin/lab/jobs/{work_id}",
                params={"session_id": session_id},
                auth=("operator", "secret"),
            )
            assert job.status_code == 200
            assert job.json()["status"] == "completed"

        view = await client.get(
            f"/v1/admin/lab/sessions/{session_id}",
            auth=("operator", "secret"),
        )
        assert view.status_code == 200

    payload = view.json()
    assert payload["mode"] == "mock" and payload["synthetic"] is True
    assert payload["final_state"]["destination"] == "Paris"
    assert payload["final_state"]["starts_on"] == "2026-10-01"
    assert payload["final_state"]["ends_on"] == "2026-10-07"
    assert payload["final_state"]["trip_created"] is True
    assert payload["final_state"]["pending_question"] == "famous_share"
    assert payload["final_state"]["pending_flow"]["type"] == "itinerary_questionnaire"
    assert payload["final_state"]["pending_flow"]["question"] == "famous_share"
    assert payload["final_state"]["pending_flow"]["trip_id"]
    assert payload["transcript"]
    assert all(run["model_calls"] == 0 for run in payload["runs"])


@pytest.mark.asyncio
async def test_inline_evaluation_work_is_excluded_from_normal_worker(engine):  # noqa: F811
    runtime = Runtime(ApplicationCoordinator(create_session_factory(engine)), graph=None)
    lab = AgentLab(runtime)
    session = await lab.create_session("mock")
    session_id = UUID(session["session_id"])

    queued = await lab.send_message(
        session_id,
        "Plan a new trip to Paris",
        evaluation_inline=True,
    )
    work_id = UUID(queued["work_id"])

    assert queued["worker_trigger"]["status"] == "inline_evaluation"
    assert await process(runtime, LAB_TENANT_ID, work_id) == "evaluation_owned"
    assert await process(runtime, LAB_TENANT_ID, work_id, evaluation_inline=True) == "completed"
