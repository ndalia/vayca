from __future__ import annotations

from langgraph.checkpoint.memory import MemorySaver
from langgraph.types import Command
from scripts.demo_disruption import (
    DEMO_DINNER_ID,
    DEMO_EXTERNAL_EVENT_ID,
    DEMO_HOTEL_ID,
    DEMO_RENTAL_ID,
    DEMO_THREAD_ID,
    DemoRuntime,
    build_fixture,
    run_demo,
)

from vayca_agent.graph import build_graph, thread_config


def _event_payload() -> dict[str, str]:
    return {
        "flight_number": "UA218",
        "arrival_at": "2026-09-10T21:05:00-05:00",
        "source": "fixture",
    }


async def _waiting_runtime() -> tuple[DemoRuntime, object, dict[str, object]]:
    runtime = DemoRuntime(build_fixture(), memory=True)
    await runtime.open()
    await runtime.seed()
    event_id = await runtime.record_event(_event_payload())
    graph = build_graph(MemorySaver(), dependencies=runtime.dependencies())
    waiting = await graph.ainvoke(
        {
            "request_id": f"vayca-demo:{event_id}",
            "tenant_id": str(runtime.fixture.tenant_id),
            "user_id": str(runtime.fixture.user.id),
            "trip_id": str(runtime.fixture.trip.id),
            "entrypoint": "event",
            "event_id": str(event_id),
            "external_event_id": DEMO_EXTERNAL_EVENT_ID,
            "event_type": "flight.arrival.updated",
            "payload": _event_payload(),
        },
        config=thread_config(DEMO_THREAD_ID),
    )
    return runtime, graph, waiting


async def test_demo_marks_only_dinner_and_rental_as_affected() -> None:
    result = await run_demo(memory=True, emit_console=False)

    assert result.initial_state["affected_item_ids"] == [
        str(DEMO_DINNER_ID),
        str(DEMO_RENTAL_ID),
    ]
    assert result.observed_impacts[str(DEMO_DINNER_ID)] == "impossible"
    assert result.observed_impacts[str(DEMO_RENTAL_ID)] == "risky"
    assert result.observed_impacts[str(DEMO_HOTEL_ID)] == "unaffected"
    assert str(DEMO_HOTEL_ID) not in result.initial_state["affected_item_ids"]


async def test_demo_interrupt_has_approval_and_no_effect_before_yes() -> None:
    runtime, graph, waiting = await _waiting_runtime()
    try:
        assert waiting["status"] == "waiting_approval"
        assert waiting["approval_ids"]
        assert waiting["proposed_action_ids"]
        assert "proposed_actions" not in waiting
        assert runtime.simulated_calls == 0
        assert runtime.forbidden_effects == 0
    finally:
        await runtime.close()


async def test_demo_yes_persists_and_replay_is_idempotent() -> None:
    result = await run_demo(memory=True, emit_console=False)

    assert result.resumed_state["approval_response"] == "approved"
    assert result.resumed_state["execution_status"] == "succeeded"
    assert result.resumed_state["verification_status"] == "verified"
    assert result.persisted is True
    assert result.simulated_calls == len(result.action_ids) == 2
    assert result.repeated_state["execution_status"] == "succeeded"
    assert result.after_status[str(DEMO_DINNER_ID)] == "impossible"
    assert result.after_status[str(DEMO_RENTAL_ID)] == "risky"
    assert result.after_status[str(DEMO_HOTEL_ID)] == "unaffected"


async def test_demo_no_skips_execution_and_keeps_approval_boundary() -> None:
    runtime, graph, waiting = await _waiting_runtime()
    try:
        rejected = await graph.ainvoke(
            Command(resume={"approved": False, "reason": "not now"}),
            config=thread_config(DEMO_THREAD_ID),
        )
        assert rejected["approval_response"] == "rejected"
        assert rejected["execution_status"] == "skipped"
        assert rejected["persisted"] is True
        assert runtime.simulated_calls == 0
        assert runtime.forbidden_effects == 0
    finally:
        await runtime.close()
