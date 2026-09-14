"""Agent Lab evaluation-history pagination and owner-scope contracts."""

from datetime import UTC, datetime
from uuid import UUID

import pytest
from tests.integration.test_postgres_persistence import engine, pytestmark  # noqa: F401

from vayca_agent.db.models import AgentEvaluation, ImprovementCandidate
from vayca_agent.db.session import create_session_factory
from vayca_agent.services.agent_lab import LAB_TENANT_ID, AgentLab
from vayca_agent.services.coordinator import ApplicationCoordinator
from vayca_agent.services.runtime import Runtime


@pytest.mark.asyncio
async def test_history_paginates_evaluations_without_cross_session_records(engine):  # noqa: F811
    factory = create_session_factory(engine)
    runtime = Runtime(ApplicationCoordinator(factory), graph=None)
    lab = AgentLab(runtime)
    first_session = UUID((await lab.create_session())["session_id"])
    second_session = UUID((await lab.create_session())["session_id"])
    first_user = lab._user_id(first_session)
    second_user = lab._user_id(second_session)
    created_at = datetime(2026, 9, 13, tzinfo=UTC)

    async with runtime.coordinator._unit_of_work() as uow:
        uow.session.add_all(
            [
                AgentEvaluation(
                    id=UUID(int=index + 1),
                    tenant_id=LAB_TENANT_ID,
                    created_by_user_id=first_user,
                    suite_id="traveler-protected",
                    case_id=f"first-{index}",
                    candidate_version="a" * 40,
                    policy_version="traveler-policy-v1",
                    mode="none",
                    status="passed",
                    hard_passed=True,
                    created_at=created_at,
                    updated_at=created_at,
                )
                for index in range(101)
            ]
            + [
                AgentEvaluation(
                    id=UUID(int=1_000_000),
                    tenant_id=LAB_TENANT_ID,
                    created_by_user_id=second_user,
                    suite_id="traveler-protected",
                    case_id="second-only",
                    candidate_version="b" * 40,
                    policy_version="traveler-policy-v1",
                    mode="none",
                    status="passed",
                    hard_passed=True,
                    created_at=created_at,
                    updated_at=created_at,
                )
            ]
        )
        uow.session.add_all(
            [
                ImprovementCandidate(
                    id=UUID(int=2_000_001),
                    tenant_id=LAB_TENANT_ID,
                    created_by_user_id=first_user,
                    case_id="first-candidate",
                    candidate_type="regression_case",
                    title="First candidate",
                ),
                ImprovementCandidate(
                    id=UUID(int=2_000_002),
                    tenant_id=LAB_TENANT_ID,
                    created_by_user_id=second_user,
                    case_id="second-candidate",
                    candidate_type="regression_case",
                    title="Second candidate",
                ),
            ]
        )

    first_page = await lab.history(first_session)
    second_page = await lab.history(first_session, offset=first_page["next_offset"])
    other_history = await lab.history(second_session)

    assert [item["case_id"] for item in first_page["evaluations"]] == [
        f"first-{index}" for index in range(100, 0, -1)
    ]
    assert first_page["offset"] == 0
    assert first_page["limit"] == 100
    assert first_page["has_more"] is True
    assert first_page["next_offset"] == 100
    assert first_page["candidates"] == [
        {
            "candidate_id": str(UUID(int=2_000_001)),
            "case_id": "first-candidate",
            "title": "First candidate",
            "candidate_type": "regression_case",
            "status": "draft",
            "evaluation": {},
            "note": None,
            "artifact": {},
        }
    ]
    assert first_page["candidates_limit"] == 100
    assert first_page["candidates_has_more"] is False
    assert [item["case_id"] for item in second_page["evaluations"]] == ["first-0"]
    assert second_page["has_more"] is False
    assert second_page["next_offset"] is None
    assert [item["case_id"] for item in other_history["evaluations"]] == ["second-only"]
    assert [item["case_id"] for item in other_history["candidates"]] == ["second-candidate"]

    with pytest.raises(ValueError, match="non-negative"):
        await lab.history(first_session, offset=-1)
