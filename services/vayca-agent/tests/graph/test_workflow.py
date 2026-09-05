from __future__ import annotations

import pytest
from langgraph.checkpoint.memory import MemorySaver
from langgraph.types import Command

from vayca_agent.graph import GraphDependencies, build_graph
from vayca_agent.graph.types import ExecutionOutcome, GraphRequest


def _event() -> dict[str, object]:
    return {
        "request_id": "request-1",
        "tenant_id": "tenant-1",
        "user_id": "user-1",
        "trip_id": "trip-1",
        "entrypoint": "event",
        "event_id": "event-1",
        "event_type": "flight.delay",
        "payload": {"delay_minutes": 120, "affected_item_ids": ["dinner"]},
    }


def _config(thread_id: str) -> dict[str, dict[str, str]]:
    return {"configurable": {"thread_id": thread_id}}


@pytest.mark.asyncio
async def test_event_interrupts_then_approved_resume_executes_once() -> None:
    dependencies = GraphDependencies()
    graph = build_graph(checkpointer=MemorySaver(), dependencies=dependencies)

    waiting = await graph.ainvoke(_event(), config=_config("thread-approval"))

    assert "__interrupt__" in waiting
    assert waiting["status"] == "waiting_approval"
    assert waiting["proposed_action_ids"]
    assert "proposed_actions" not in waiting
    assert dependencies._default_backend.executions == {}

    completed = await graph.ainvoke(
        Command(resume={"approved": True}),
        config=_config("thread-approval"),
    )

    assert completed["approval_response"] == "approved"
    assert completed["execution_status"] == "succeeded"
    assert completed["verification_status"] == "verified"
    assert completed["status"] == "completed"
    assert len(dependencies._default_backend.executions) == 1

    # Replaying the same resume against the stable thread is safe and does not
    # issue a second idempotent execution.
    repeated = await graph.ainvoke(
        Command(resume={"approved": True}),
        config=_config("thread-approval"),
    )
    assert repeated["execution_status"] == "succeeded"
    assert len(dependencies._default_backend.executions) == 1


@pytest.mark.asyncio
async def test_rejection_records_response_and_skips_execution() -> None:
    dependencies = GraphDependencies()
    graph = build_graph(checkpointer=MemorySaver(), dependencies=dependencies)

    await graph.ainvoke(_event(), config=_config("thread-rejection"))
    rejected = await graph.ainvoke(
        Command(resume={"approved": False, "reason": "not now"}),
        config=_config("thread-rejection"),
    )

    assert rejected["approval_response"] == "rejected"
    assert rejected["execution_status"] == "skipped"
    assert rejected["status"] == "rejected"
    assert dependencies._default_backend.executions == {}
    assert rejected["persisted"] is True


@pytest.mark.asyncio
async def test_message_without_disruption_uses_no_approval_route() -> None:
    dependencies = GraphDependencies()
    graph = build_graph(checkpointer=MemorySaver(), dependencies=dependencies)

    result = await graph.ainvoke(
        {
            "request_id": "message-1",
            "tenant_id": "tenant-1",
            "user_id": "user-1",
            "entrypoint": "message",
            "message_id": "message-1",
            "request_text": "Show me my itinerary",
        },
        config=_config("thread-message"),
    )

    assert "__interrupt__" not in result
    assert result["proposed_action_ids"] == []
    assert result["execution_status"] == "skipped"
    assert result["verification_status"] == "not_required"
    assert result["status"] == "completed"


@pytest.mark.asyncio
async def test_callback_error_takes_bounded_error_response_path() -> None:
    async def failing_context(request: GraphRequest):
        raise RuntimeError("context store unavailable")

    graph = build_graph(
        checkpointer=MemorySaver(),
        dependencies=GraphDependencies(load_context=failing_context),
    )

    result = await graph.ainvoke(
        {"request_id": "error-1", "tenant_id": "tenant-1", "entrypoint": "event"},
        config=_config("thread-error"),
    )

    assert result["error_code"] == "load_context_failed"
    assert result["status"] == "failed"
    assert "couldn't complete" in result["response_text"]


@pytest.mark.asyncio
async def test_execution_receives_explicit_idempotency_key() -> None:
    keys: list[str] = []

    async def execute(
        request: GraphRequest,
        action_id: str,
        idempotency_key: str,
    ) -> ExecutionOutcome:
        keys.append(idempotency_key)
        return ExecutionOutcome(status="succeeded")

    graph = build_graph(
        checkpointer=MemorySaver(),
        dependencies=GraphDependencies(execute=execute),
    )

    await graph.ainvoke(_event(), config=_config("thread-key"))
    await graph.ainvoke(
        Command(resume={"approved": True}),
        config=_config("thread-key"),
    )
    await graph.ainvoke(
        Command(resume={"approved": True}),
        config=_config("thread-key"),
    )

    assert len(keys) == 1
    assert keys[0].startswith("execution:request-1:")
