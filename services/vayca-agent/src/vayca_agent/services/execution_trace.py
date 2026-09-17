"""Bounded execution metadata; private content stays in authorized experience storage."""

from __future__ import annotations

import logging
import math
import re
from collections.abc import Awaitable, Callable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from functools import wraps
from time import monotonic
from typing import Any, ParamSpec, TypeVar
from uuid import uuid4

from opentelemetry import trace
from opentelemetry.trace import Status, StatusCode

_ACTIVE: ContextVar[dict[str, Any] | None] = ContextVar("vayca_execution_trace", default=None)
_LOG = logging.getLogger(__name__)
_COUNTS = {
    "input_tokens",
    "output_tokens",
    "cached_tokens",
    "latency_ms",
    "result_count",
    "decisions_evaluated",
    "decisions_invalidated",
    "decisions_preserved",
    "state_changes",
}
_SPAN_NAMES = {
    "vayca.agent",
    "vayca.replan",
    "vayca.trip_generation",
    "context.update",
    "invalidation.resolve",
    "places.search",
    "places.details",
    "places.hours",
    "route.estimate",
    "weather.get",
    "flight.status",
    "llm.generate",
    "llm.result",
    "itinerary.validate",
    "response",
}
_LABELS = {"model", "prompt_version", "agent_version", "tool", "status", "cost_status"}
P = ParamSpec("P")
R = TypeVar("R")


def sanitize_trace(attributes: Mapping[str, Any]) -> dict[str, Any]:
    """Allowlist operational values, never attempt to redact arbitrary private prose."""
    clean: dict[str, Any] = {}
    for key, value in attributes.items():
        if key in _COUNTS:
            if isinstance(value, (list, tuple, dict)):
                clean[key] = len(value)
            elif (
                isinstance(value, (int, float))
                and not isinstance(value, bool)
                and math.isfinite(value)
            ):
                clean[key] = min(10**12, max(0, value))
        elif key in _LABELS and isinstance(value, str):
            if re.fullmatch(r"[a-zA-Z0-9_.:/-]{1,100}", value):
                clean[key] = value
        elif key == "success" and isinstance(value, bool):
            clean[key] = value
        elif key == "estimated_cost" and isinstance(value, (str, int, float)):
            if re.fullmatch(r"\d+(?:\.\d+)?", str(value)):
                clean[key] = str(value)
    return clean


def execution_log_payload(value: Mapping[str, Any]) -> dict[str, Any]:
    result: dict[str, Any] = {"schema": "vayca.execution.v1", **sanitize_trace(value)}
    trace_id = value.get("trace_id")
    if isinstance(trace_id, str) and re.fullmatch(r"[0-9a-f]{32}", trace_id):
        result["trace_id"] = trace_id
    events = value.get("events")
    result["events"] = [
        {"name": event["name"], **sanitize_trace(event)}
        for event in (events[:100] if isinstance(events, list) else [])
        if isinstance(event, Mapping)
        and isinstance(event.get("name"), str)
        and event["name"] in _SPAN_NAMES
    ]
    return result


def current_trace_id() -> str | None:
    active = _ACTIVE.get()
    return str(active["trace_id"]) if active else None


def record_trace(name: str, **attributes: Any) -> None:
    active = _ACTIVE.get()
    if active is None or name not in _SPAN_NAMES or len(active["events"]) >= 100:
        return
    clean = sanitize_trace(attributes)
    active["events"].append({"name": name, **clean})
    trace.get_current_span().add_event(name, attributes=clean)


@contextmanager
def execution_span(name: str, **attributes: Any) -> Iterator[dict[str, Any]]:
    """Nest in an execution; log one capped record even when no exporter is configured."""
    name = name if name in _SPAN_NAMES else "response"
    parent = _ACTIVE.get()
    current: dict[str, Any] = (
        parent
        if parent is not None
        else {
            "schema": "vayca.execution.v1",
            "trace_id": uuid4().hex,
            "agent_version": "targeted-replan-v1",
            "events": [],
        }
    )
    token = _ACTIVE.set(current)
    started = monotonic()
    success = False
    tracer = trace.get_tracer("vayca.agent", "1")
    try:
        # Exceptions can contain prompts, URLs, and credentials; record status only.
        with tracer.start_as_current_span(
            name,
            attributes=sanitize_trace(attributes),
            record_exception=False,
            set_status_on_exception=False,
        ) as span:
            span_context = span.get_span_context()
            if parent is None and span_context.is_valid:
                current["trace_id"] = format(span_context.trace_id, "032x")
            try:
                yield current
                success = True
            finally:
                span.set_status(Status(StatusCode.OK if success else StatusCode.ERROR))
                record_trace(
                    name,
                    **{
                        **attributes,
                        "success": success,
                        "latency_ms": round((monotonic() - started) * 1000),
                    },
                )
    finally:
        _ACTIVE.reset(token)
        if parent is None:
            current["success"] = success
            current["latency_ms"] = round((monotonic() - started) * 1000)
            _LOG.info("vayca execution", extra={"vayca_execution": current})


def traced_execution(name: str) -> Callable[[Callable[P, Awaitable[R]]], Callable[P, Awaitable[R]]]:
    def decorate(function: Callable[P, Awaitable[R]]) -> Callable[P, Awaitable[R]]:
        @wraps(function)
        async def run(*args: P.args, **kwargs: P.kwargs) -> R:
            with execution_span(name):
                return await function(*args, **kwargs)

        return run

    return decorate


def evaluation_trace(run: Mapping[str, Any]) -> dict[str, Any] | None:
    """Export metadata only, with the same explicit consent boundary as experience data."""
    provenance = run.get("provenance", {})
    if not isinstance(provenance, Mapping) or (
        provenance.get("training_eligible") is not True
        or provenance.get("redaction_status") != "redacted"
        or not provenance.get("consent_version")
        or provenance.get("contains_pii") is not False
    ):
        return None
    return {
        "schema": "vayca.eval-trace.v1",
        **sanitize_trace(run),
        "events": execution_log_payload(run)["events"],
    }
