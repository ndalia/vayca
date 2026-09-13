"""Golden multi-turn traveler conversations on the durable private intake path."""

import pytest
from evals.traveler_harness import load_traveler_cases, replay_traveler_case
from tests.integration.test_postgres_persistence import engine, pytestmark  # noqa: F401

from vayca_agent.db.session import create_session_factory
from vayca_agent.services.coordinator import ApplicationCoordinator
from vayca_agent.services.runtime import Runtime


@pytest.mark.asyncio
@pytest.mark.parametrize("case", load_traveler_cases(), ids=lambda item: item.case_id)
async def test_golden_traveler_conversation(case, engine):  # noqa: F811
    runtime = Runtime(
        ApplicationCoordinator(create_session_factory(engine)),
        graph=None,
    )

    report = await replay_traveler_case(runtime, case)

    assert report.passed, report.as_dict()
