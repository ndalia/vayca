"""Construction and invocation helpers for the explicit VAYCA StateGraph."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, cast

from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import Command

from .dependencies import GraphDependencies
from .nodes import make_nodes, route_approval, route_error_or, route_policy
from .state import GraphInput, GraphState


def build_graph(
    checkpointer: BaseCheckpointSaver[Any],
    dependencies: GraphDependencies | None = None,
) -> CompiledStateGraph[GraphState, None, GraphInput, GraphState]:
    """Compile the resumable graph with an injected LangGraph checkpointer."""

    deps = (dependencies or GraphDependencies()).resolved()
    nodes = make_nodes(deps)
    builder = StateGraph(
        GraphState,
        input_schema=GraphInput,
        output_schema=GraphState,
    )
    for name, node in nodes.items():
        # The nodes are stored in a name-indexed factory map, so their
        # individual TypedDict return types are erased at this loop boundary.
        builder.add_node(name, cast(Any, node))

    builder.add_edge(START, "load_context")
    builder.add_conditional_edges(
        "load_context",
        route_error_or("classify"),
        {"classify": "classify", "error": "error"},
    )
    builder.add_conditional_edges(
        "classify",
        route_error_or("disruption"),
        {"disruption": "disruption", "error": "error"},
    )
    builder.add_conditional_edges(
        "disruption",
        route_error_or("propose_actions"),
        {"propose_actions": "propose_actions", "error": "error"},
    )
    builder.add_conditional_edges(
        "propose_actions",
        route_error_or("policy"),
        {"policy": "policy", "error": "error"},
    )
    builder.add_conditional_edges(
        "policy",
        route_policy,
        {
            "ensure_approval": "ensure_approval",
            "execute": "execute",
            "persist": "persist",
            "error": "error",
        },
    )
    builder.add_edge("ensure_approval", "approval")
    builder.add_conditional_edges(
        "approval",
        route_approval,
        {"execute": "execute", "persist": "persist", "error": "error"},
    )
    builder.add_conditional_edges(
        "execute",
        route_error_or("verify"),
        {"verify": "verify", "error": "error"},
    )
    builder.add_conditional_edges(
        "verify",
        route_error_or("persist"),
        {"persist": "persist", "error": "error"},
    )
    builder.add_conditional_edges(
        "persist",
        route_error_or("respond"),
        {"respond": "respond", "error": "error"},
    )
    builder.add_edge("error", "respond")
    builder.add_edge("respond", END)
    return builder.compile(checkpointer=checkpointer)


create_graph = build_graph


def thread_config(thread_id: str) -> RunnableConfig:
    """Build the stable config key required for checkpoint resume."""

    if not thread_id or not thread_id.strip():
        raise ValueError("thread_id is required for a resumable graph")
    return {"configurable": {"thread_id": thread_id}}


async def invoke_graph(
    graph: CompiledStateGraph[GraphState, None, GraphInput, GraphState],
    request: GraphInput | Command,
    *,
    thread_id: str,
) -> Mapping[str, object]:
    """Invoke or resume a graph using the caller-owned stable thread ID."""

    return await graph.ainvoke(request, config=thread_config(thread_id))


run_graph = invoke_graph
