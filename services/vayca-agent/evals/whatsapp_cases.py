"""Small, redacted WhatsApp cases for offline replay and live-test evidence."""

from __future__ import annotations

import re
from collections.abc import Mapping
from datetime import date
from enum import StrEnum
from typing import Any
from uuid import NAMESPACE_URL, uuid4, uuid5

from vayca_agent.services.plan_conversation import plan_intent
from vayca_agent.services.trip_creation import (
    is_trip_creation_request,
    parse_trip_request,
    trip_creation_question,
)

from .traveler_quality import sanitize_trace


class EvidenceStatus(StrEnum):
    PASSED = "PASSED"
    FAILED = "FAILED"
    BLOCKED = "BLOCKED"
    FIXTURE = "FIXTURE"
    UNVERIFIED = "UNVERIFIED"


_PHONE_RE = re.compile(r"(?<!\d)(?:\+?1[\s.-]?)?(?:\(\d{3}\)|\d{3})[\s.-]\d{3}[\s.-]\d{4}(?!\d)")


def redact_evidence(value: Any) -> Any:
    """Sanitize existing trace data and redact phone numbers in free text."""

    value = sanitize_trace(value)
    if isinstance(value, Mapping):
        return {str(key): redact_evidence(item) for key, item in value.items()}
    if isinstance(value, list):
        return [redact_evidence(item) for item in value]
    if isinstance(value, str):
        return _PHONE_RE.sub("[REDACTED_PHONE]", value)
    return value


def _fixture_uuid(case_id: str, name: str) -> str:
    return str(uuid5(NAMESPACE_URL, f"vayca-whatsapp-fixture:{case_id}:{name}"))


def _flexible_planning_fixture(case_id: str) -> dict[str, Any]:
    user_id = _fixture_uuid(case_id, "user")
    trip_id = _fixture_uuid(case_id, "trip")
    return {
        "tenant_id": _fixture_uuid(case_id, "tenant"),
        "user_id": user_id,
        "traveler": {"id": user_id, "name": "Synthetic traveler"},
        "conversation_id": _fixture_uuid(case_id, "conversation"),
        "trip_id": trip_id,
        "trip": {"id": trip_id, "status": "not_created", "destination": "Paris"},
        "flight_id": _fixture_uuid(case_id, "flight"),
        "preferences": {"pace": "relaxed", "interests": ["food", "neighborhoods"]},
        "conversation_state": {"pending_trip_creation": None, "canonical_revision": None},
        "flight_state": {"status": "not_assigned"},
    }


class WhatsAppCase:
    """A named case contract that is safe to replay before live WhatsApp use."""

    def __init__(
        self,
        *,
        case_id: str,
        title: str,
        messages: tuple[str, ...],
        fixture: Mapping[str, Any],
        expected: Mapping[str, Any],
        regression_test: str,
        tags: tuple[str, ...] = (),
    ) -> None:
        self.case_id = case_id
        self.title = title
        self.messages = messages
        self.fixture = dict(fixture)
        self.expected = dict(expected)
        self.regression_test = regression_test
        self.tags = tags

    def run_marker(self) -> str:
        return f"vayca-run-{self.case_id}-{uuid4().hex[:12]}"

    def marked_messages(self, marker: str) -> tuple[str, ...]:
        return tuple(f"{message}\n[run:{marker}]" for message in self.messages)

    def as_dict(self) -> dict[str, Any]:
        return {
            "case_id": self.case_id,
            "title": self.title,
            "tags": list(self.tags),
            "messages": list(self.messages),
            "fixture": redact_evidence(self.fixture),
            "expected": redact_evidence(self.expected),
            "regression_test": self.regression_test,
            "fixture_status": EvidenceStatus.FIXTURE.value,
        }


def flexible_planning_case() -> WhatsAppCase:
    case_id = "planning.flexible-month-without-flight"
    return WhatsAppCase(
        case_id=case_id,
        title="Flexible Paris planning does not require flight details",
        tags=("planning", "ambiguity", "whatsapp"),
        messages=("Plan a 5 day trip to Paris anytime in October",),
        fixture=_flexible_planning_fixture(case_id),
        expected={
            "intent": "create",
            "destination": "Paris",
            "duration_days": 5,
            "month": 10,
            "authz": "owner_scoped",
            "reply_contains": ("start and end dates", "October"),
            "requires_flight_details": False,
        },
        regression_test=(
            "services/vayca-agent/tests/services/test_trip_creation.py::"
            "test_duration_prefixed_creation_routes_without_a_flight"
        ),
    )


def itinerary_photo_case() -> WhatsAppCase:
    case_id = "itinerary.photos-owner-scoped"
    fixture = _flexible_planning_fixture(case_id)
    fixture["trip"] = {
        "id": fixture["trip_id"],
        "status": "ready",
        "destination": "Paris",
        "canonical_revision": 7,
        "source_photo_count": 2,
    }
    fixture["conversation_state"] = {
        "pending_trip_creation": None,
        "canonical_revision": 7,
    }
    return WhatsAppCase(
        case_id=case_id,
        title="Photo requests stay on the owner-scoped itinerary",
        tags=("photos", "authorization", "whatsapp"),
        messages=("Give me photos of the itinerary",),
        fixture=fixture,
        expected={
            "intent": "photos",
            "authz": "owner_scoped",
            "reply_contains": ("saved itinerary photo", "private itinerary"),
            "canonical_revision": "unchanged",
            "outbox": {"status": "queued", "count": 1},
            "requires_flight_details": False,
        },
        regression_test=(
            "services/vayca-agent/tests/services/test_plan_conversation_flow.py::"
            "test_photo_request_routes_to_the_existing_itinerary_flow"
        ),
    )


WHATSAPP_CASES: tuple[WhatsAppCase, ...] = (flexible_planning_case(), itinerary_photo_case())


def get_whatsapp_case(case_id: str) -> WhatsAppCase:
    for case in WHATSAPP_CASES:
        if case.case_id == case_id:
            return case
    raise KeyError(case_id)


def replay_local_case(
    case: WhatsAppCase,
    *,
    reference_date: date,
    marker: str | None = None,
) -> dict[str, Any]:
    """Replay the deterministic intake seam without DB, WhatsApp, or providers."""

    run_marker = marker or case.run_marker()
    inbound = case.marked_messages(run_marker)[0]
    expected = case.expected
    if case.expected.get("intent") == "photos":
        request = None
        route = plan_intent(inbound) or "unknown"
        reply = None
        checks = [
            {
                "id": "intent",
                "status": EvidenceStatus.PASSED.value
                if route == case.expected["intent"]
                else EvidenceStatus.FAILED.value,
                "expected": case.expected["intent"],
                "observed": route,
            },
            {
                "id": "no_flight_prerequisite",
                "status": EvidenceStatus.PASSED.value
                if route == "photos"
                else EvidenceStatus.FAILED.value,
                "observed": route,
            },
        ]
    else:
        request = parse_trip_request(inbound, reference_date=reference_date)
        route = "create" if is_trip_creation_request(inbound) else "unknown"
        reply = trip_creation_question(request) if request is not None else None
        checks = [
            {
                "id": "intent",
                "status": EvidenceStatus.PASSED.value
                if route == expected["intent"]
                else EvidenceStatus.FAILED.value,
                "expected": expected["intent"],
                "observed": route,
            },
            {
                "id": "parsed_request",
                "status": EvidenceStatus.PASSED.value
                if request is not None
                else EvidenceStatus.FAILED.value,
                "observed": request is not None,
            },
            {
                "id": "destination",
                "status": EvidenceStatus.PASSED.value
                if request is not None and request.destination == expected["destination"]
                else EvidenceStatus.FAILED.value,
                "expected": expected["destination"],
                "observed": request.destination if request is not None else None,
            },
            {
                "id": "duration",
                "status": EvidenceStatus.PASSED.value
                if request is not None and request.duration_days == expected["duration_days"]
                else EvidenceStatus.FAILED.value,
                "expected": expected["duration_days"],
                "observed": request.duration_days if request is not None else None,
            },
            {
                "id": "month",
                "status": EvidenceStatus.PASSED.value
                if request is not None and request.month == expected["month"]
                else EvidenceStatus.FAILED.value,
                "expected": expected["month"],
                "observed": request.month if request is not None else None,
            },
            {
                "id": "no_flight_prerequisite",
                "status": EvidenceStatus.PASSED.value
                if reply is not None and "flight details" not in reply.casefold()
                else EvidenceStatus.FAILED.value,
                "observed": reply,
            },
            {
                "id": "actionable_reply",
                "status": EvidenceStatus.PASSED.value
                if reply is not None
                and all(
                    fragment.casefold() in reply.casefold()
                    for fragment in expected["reply_contains"]
                )
                else EvidenceStatus.FAILED.value,
                "expected": list(expected["reply_contains"]),
                "observed": reply,
            },
        ]
    passed = all(check["status"] == EvidenceStatus.PASSED.value for check in checks)
    status = EvidenceStatus.PASSED.value if passed else EvidenceStatus.FAILED.value
    return redact_evidence(
        {
            "case_id": case.case_id,
            "title": case.title,
            "run_marker": run_marker,
            "status": status,
            "scope": "offline deterministic parser replay",
            "transcript": [
                {"role": "user", "text": inbound},
                {"role": "assistant", "text": reply},
            ],
            "checks": checks,
            "fixture": {"status": EvidenceStatus.FIXTURE.value, "data": case.fixture},
            "authz": {
                "status": EvidenceStatus.UNVERIFIED.value,
                "expected": expected["authz"],
            },
            "database": {
                "canonical_revision": {"status": EvidenceStatus.UNVERIFIED.value, "value": None},
                "outbox": {"status": EvidenceStatus.UNVERIFIED.value, "message_count": None},
            },
            "live_whatsapp": {"status": EvidenceStatus.UNVERIFIED.value},
            "finding": {
                "classification": "none" if passed else "behavioral_failure",
                "regression_test": case.regression_test,
            },
        }
    )


__all__ = [
    "EvidenceStatus",
    "WHATSAPP_CASES",
    "WhatsAppCase",
    "flexible_planning_case",
    "get_whatsapp_case",
    "redact_evidence",
    "replay_local_case",
]
