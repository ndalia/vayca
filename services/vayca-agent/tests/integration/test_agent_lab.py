"""Durable Agent Lab coverage; skipped when the required Postgres is absent."""

from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID

import pytest
from tests.integration.test_postgres_persistence import engine, pytestmark  # noqa: F401

from vayca_agent.db.models import AgentRun, ModelCall
from vayca_agent.db.session import create_session_factory
from vayca_agent.services.agent_lab import LAB_TENANT_ID, AgentLab
from vayca_agent.services.coordinator import ApplicationCoordinator
from vayca_agent.services.inbox import process
from vayca_agent.services.runtime import Runtime


@pytest.mark.asyncio
async def test_scenario_catalog_explains_actual_script_and_checks(engine):  # noqa: F811
    factory = create_session_factory(engine)
    lab = AgentLab(Runtime(ApplicationCoordinator(factory), graph=None))
    catalog = await lab.list_suites()
    for suite in catalog["suites"]:
        source = {case.case_id: case for case in lab._eval_cases(suite["suite_id"])}
        for case in suite["cases"]:
            assert case["turns"] == list(source[case["case_id"]].turns)
            assert case["expected"] == source[case["case_id"]].expected
            assert case["family_id"]
            assert case["source"] == "synthetic"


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


@pytest.mark.asyncio
async def test_mock_webhook_uses_the_durable_inbox_without_whatsapp(engine):  # noqa: F811
    factory = create_session_factory(engine)
    runtime = Runtime(ApplicationCoordinator(factory), graph=None)
    lab = AgentLab(runtime)
    session = await lab.create_session(
        "mock", transport="mock-webhook", mock_sender="mock:+15550000001"
    )
    session_id = UUID(session["session_id"])

    queued = await lab.send_mock_webhook(
        session_id,
        sender="mock:+15550000001",
        text="Plan my trip",
        message_id="mock-message-1",
        timestamp=datetime(2026, 9, 16, tzinfo=UTC),
    )

    assert queued["worker_trigger"]["status"] == "inline_evaluation"
    assert (
        await process(runtime, LAB_TENANT_ID, UUID(queued["work_id"]), evaluation_inline=True)
        == "completed"
    )
    view = await lab.view(session_id)

    assert view["transport"] == "mock-webhook"
    assert view["mock_sender"] == "mock:+15550000001"
    assert view["transcript"][0]["transport"] == "mock-webhook"


@pytest.mark.asyncio
async def test_daily_live_budget_blocks_after_recorded_model_cost(engine):  # noqa: F811
    factory = create_session_factory(engine)
    runtime = Runtime(ApplicationCoordinator(factory), graph=None)
    lab = AgentLab(runtime, daily_model_budget_usd=Decimal("1.00"))
    session = await lab.create_session()
    session_id = UUID(session["session_id"])
    user_id = lab._user_id(session_id)

    async with runtime.coordinator._unit_of_work() as uow:
        run = AgentRun(
            tenant_id=LAB_TENANT_ID,
            user_id=user_id,
            conversation_id=session_id,
            task_type="agent_lab",
        )
        uow.session.add(run)
        await uow.session.flush()
        uow.session.add(
            ModelCall(
                tenant_id=LAB_TENANT_ID,
                run_id=run.id,
                provider="openai",
                model="gpt-test",
                model_tier="fast",
                task_type="agent_lab",
                requested_at=datetime.now(UTC),
                estimated_cost=Decimal("1.01"),
            )
        )

    budget = await lab.daily_model_budget()
    assert budget["blocked"] is True
    assert Decimal(str(budget["used_usd"])) == Decimal("1.01000000")
    with pytest.raises(ValueError, match="budget is exhausted"):
        await lab._enforce_live_budget()
