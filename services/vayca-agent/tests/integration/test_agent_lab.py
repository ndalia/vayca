"""Durable Agent Lab coverage; skipped when the required Postgres is absent."""

from uuid import UUID

import pytest
from tests.integration.test_postgres_persistence import engine, pytestmark  # noqa: F401

from vayca_agent.db.session import create_session_factory
from vayca_agent.services.agent_lab import LAB_TENANT_ID, AgentLab
from vayca_agent.services.coordinator import ApplicationCoordinator
from vayca_agent.services.inbox import process
from vayca_agent.services.runtime import Runtime


@pytest.mark.asyncio
async def test_mock_trip_intake_is_durable_scoped_and_model_free(engine):  # noqa: F811
    factory = create_session_factory(engine)
    runtime = Runtime(ApplicationCoordinator(factory), graph=None)
    lab = AgentLab(runtime)
    session = await lab.create_session()
    session_id = UUID(session["session_id"])

    async def send(text: str) -> dict:
        queued = await lab.send_message(session_id, text)
        assert await process(runtime, LAB_TENANT_ID, UUID(queued["work_id"])) == "completed"
        return await lab.view(session_id)

    first = await send("Plan my trip")
    second = await send("Paris")
    final = await send("October 1-7, 2026")

    assert [item["question_key"] for item in final["transcript"] if item["question_key"]] == [
        "destination",
        "dates",
    ]
    assert second["final_state"]["pending_question"] == "dates"
    assert final["final_state"]["trip_created"] is True
    assert final["final_state"]["destination"] == "Paris"
    assert final["final_state"]["starts_on"] == "2026-10-01"
    assert final["final_state"]["ends_on"] == "2026-10-07"
    assert len(final["runs"]) == 3
    assert all(run["model_calls"] == 0 for run in final["runs"])
    assert first["mode"] == "mock"

    reset = await lab.reset_session(session_id)
    reset_view = await lab.view(UUID(reset["session_id"]))
    assert reset["session_id"] != str(session_id)
    assert reset_view["transcript"] == []
    assert reset_view["final_state"]["trip_created"] is False
