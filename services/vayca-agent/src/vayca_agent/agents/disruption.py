"""Small deterministic seams for the first disruption workflow.

These functions intentionally do not call a model.  A configured model can be
introduced behind the dependency callbacks without changing graph state or
routing.
"""

from __future__ import annotations

import re

from vayca_agent.graph.types import (
    ContextSnapshot,
    DisruptionAnalysis,
    GraphRequest,
)

_DISRUPTION_WORDS = re.compile(r"\b(delay(?:ed)?|disruption|cancel(?:led|lation)?|missed)\b", re.I)


def classify_request(request: GraphRequest) -> str:
    """Classify a message or event without an external model call."""

    if request.intent:
        return request.intent[:80]
    if request.entrypoint == "event" or request.event_type:
        return "disruption"
    if _DISRUPTION_WORDS.search(request.text):
        return "disruption"
    return "message"


def find_disruption(
    request: GraphRequest,
    context: ContextSnapshot,
) -> DisruptionAnalysis:
    """Turn a bounded event/message into a deterministic impact summary."""

    payload = request.payload
    delay_value = payload.get("delay_minutes")
    delay_minutes: int | None = None
    if isinstance(delay_value, (int, float)) and not isinstance(delay_value, bool):
        delay_minutes = int(delay_value)
    elif isinstance(delay_value, str):
        try:
            delay_minutes = int(delay_value.strip())
        except ValueError:
            delay_minutes = None

    event_text = " ".join(value for value in (request.event_type or "", request.text) if value)
    is_disruption = (delay_minutes is not None and delay_minutes > 0) or bool(
        _DISRUPTION_WORDS.search(event_text)
    )
    affected = context.affected_item_ids
    if not is_disruption:
        return DisruptionAnalysis(
            actionable=False,
            summary="No disruption signal was found.",
            affected_item_ids=(),
            severity="none",
        )

    if delay_minutes is not None and delay_minutes >= 180:
        severity = "high"
    elif delay_minutes is not None and delay_minutes >= 60:
        severity = "medium"
    else:
        severity = "medium"

    if delay_minutes is not None:
        summary = f"Travel disruption detected: delay of {delay_minutes} minutes."
    else:
        summary = "Travel disruption detected; itinerary dependencies need review."
    return DisruptionAnalysis(
        actionable=True,
        summary=summary,
        affected_item_ids=affected,
        severity=severity,
    )
