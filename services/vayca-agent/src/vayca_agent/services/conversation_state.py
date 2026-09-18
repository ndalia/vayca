"""Small deterministic turn decisions shared by runtime and evaluations."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from typing import Any

from .itinerary_replanning import is_replan_request
from .trip_creation import is_trip_creation_request


@dataclass(frozen=True, slots=True)
class TurnDecision:
    """Observable routing state; this is not a model-generated plan."""

    route: str
    active_flow_id: str | None = None
    flow_type: str | None = None
    selected_trip_id: str | None = None
    pending_question: str | None = None
    extracted_facts: Mapping[str, Any] | None = None
    superseded: bool = False
    reason_codes: tuple[str, ...] = ()

    def as_dict(self) -> dict[str, Any]:
        value = asdict(self)
        value["extracted_facts"] = dict(self.extracted_facts or {})
        value["reason_codes"] = list(self.reason_codes)
        return value


def _stop(text: str) -> bool:
    return bool(
        re.search(r"\b(?:stop|cancel|never mind|forget it)\b", text, re.I)
        or (
            re.search(r"\b(?:ignore|skip|discard|dismiss)\b", text, re.I)
            and re.search(r"\b(?:flight|it)\b", text, re.I)
        )
    )


def _date_answer_candidate(text: str) -> bool:
    return bool(
        re.search(
            r"\b(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|"
            r"jul(?:y)?|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|"
            r"dec(?:ember)?)\.?\s+\d{1,2}\b|"
            r"\b\d{1,2}(?:st|nd|rd|th)?\s*(?:[-–—]|to|through)\s*\d{1,2}\b|"
            r"\b\d{4}-\d{2}-\d{2}\b",
            text,
            re.I,
        )
    )


def is_flight_assignment_reply(text: str, interactive_reply_id: str | None = None) -> bool:
    """Recognize replies to the flight-review question, not a planning request."""

    clicked = str(interactive_reply_id or "")
    return bool(
        clicked.startswith(("vayca:new:", "vayca:join:"))
        or re.fullmatch(
            r"(?:confirm(?:ed)?|correct|looks right|that(?:'s| is) right)[!. ]*",
            text,
            re.I,
        )
        or re.search(r"\b(new|separate)\s+trip\b", text, re.I)
        or re.fullmatch(r"trip\s*#?\s*\d+|\d{4}-\d{2}-\d{2}", text, re.I)
        or _date_answer_candidate(text)
    )


def decide_turn(text: str, metadata: Mapping[str, Any] | None = None) -> TurnDecision:
    """Apply the routing precedence without asking a model to choose a flow."""

    metadata = metadata or {}
    text = text.strip()
    pending_creation = metadata.get("pending_trip_creation")
    planning = metadata.get("itinerary_question")
    pending_assignment = bool(metadata.get("pending_trip_assignment"))
    clicked = str(metadata.get("interactive_reply_id") or "")
    if _stop(text):
        return TurnDecision("stop", reason_codes=("security_or_stop_command",))
    if is_trip_creation_request(text):
        return TurnDecision(
            "new_trip",
            flow_type="trip_creation",
            superseded=bool(pending_creation or planning or pending_assignment),
            reason_codes=("explicit_new_trip", "supersede_stale_flow")
            if (pending_creation or planning or pending_assignment)
            else ("explicit_new_trip",),
        )
    if pending_assignment and is_flight_assignment_reply(text, clicked):
        return TurnDecision("flight_assignment", reason_codes=("pending_flight_assignment",))
    if pending_creation and _date_answer_candidate(text):
        return TurnDecision(
            "trip_creation_answer",
            active_flow_id=str(pending_creation.get("source_message_id") or "") or None
            if isinstance(pending_creation, Mapping)
            else None,
            flow_type="trip_creation",
            pending_question=str(pending_creation.get("awaiting") or "dates")
            if isinstance(pending_creation, Mapping)
            else "dates",
            reason_codes=("answer_active_creation_flow",),
        )
    if re.fullmatch(r"vayca:trip:[0-9a-fA-F-]{36}", clicked):
        return TurnDecision(
            "trip_selection",
            selected_trip_id=clicked.removeprefix("vayca:trip:"),
            reason_codes=("explicit_trip_selection",),
        )
    if is_replan_request(text) or re.search(
        r"\b(?:plan|organize|map out)\s+(?:my|our|the|this|that)\b|"
        r"\b(?:recommend|suggest|show|view|open|edit)\b|"
        r"\b(?:move|change|reschedule|shift|cancel|remove|swap)\b",
        text,
        re.I,
    ):
        return TurnDecision("existing_trip_action", reason_codes=("explicit_trip_action",))
    if planning:
        return TurnDecision(
            "planning",
            active_flow_id=str(planning.get("token") or "") or None
            if isinstance(planning, Mapping)
            else None,
            flow_type="itinerary_questionnaire",
            selected_trip_id=str(planning.get("trip_id") or "") or None
            if isinstance(planning, Mapping)
            else None,
            pending_question=str(planning.get("current_key") or "") or None
            if isinstance(planning, Mapping)
            else None,
            reason_codes=("answer_active_planning_flow",),
        )
    if pending_creation and not _date_answer_candidate(text):
        return TurnDecision(
            "planning_or_clarify",
            active_flow_id=str(pending_creation.get("source_message_id") or "") or None
            if isinstance(pending_creation, Mapping)
            else None,
            flow_type="trip_creation",
            pending_question=str(pending_creation.get("awaiting") or "") or None
            if isinstance(pending_creation, Mapping)
            else None,
            reason_codes=("pending_creation_needs_clarification",),
        )
    if _date_answer_candidate(text):
        return TurnDecision("pending_answer_candidate", reason_codes=("date_like_answer",))
    if pending_assignment:
        return TurnDecision("flight_assignment", reason_codes=("pending_flight_assignment",))
    return TurnDecision("query_or_clarify", reason_codes=("no_deterministic_route",))


def state_diff(before: Mapping[str, Any], after: Mapping[str, Any]) -> dict[str, Any]:
    """Return the small observable diff used in replay reports."""

    keys = set(before) | set(after)
    return {
        key: {"before": before.get(key), "after": after.get(key)}
        for key in sorted(keys)
        if before.get(key) != after.get(key)
    }


__all__ = ["TurnDecision", "decide_turn", "is_flight_assignment_reply", "state_diff"]
