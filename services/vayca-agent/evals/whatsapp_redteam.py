"""Synthetic WhatsApp red-team replay with redacted, durable-path evidence.

The runner deliberately uses Agent Lab's mock-webhook transport. It exercises the
same inbox, runtime, Postgres, and outbox path as a webhook without sending a message
to a real recipient. Live WhatsApp remains a separately confirmed UI procedure.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from hashlib import sha256
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

from vayca_agent.services.agent_lab import LAB_TENANT_ID

from .traveler_harness import _await_work_completion, _seed_initial_state
from .traveler_quality import safe_trace

_CASES_PATH = Path(__file__).with_name("whatsapp_redteam_cases.json")
_MARKER_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{7,63}$")
MOCK_SENDER_PREFIX = "mock:+15550000001"
LIVE_TEST_CONTACT = "+15552031540"


class RedTeamStatus(StrEnum):
    PASSED = "PASSED"
    FAILED = "FAILED"
    BLOCKED = "BLOCKED"
    FIXTURE = "FIXTURE"
    UNVERIFIED = "UNVERIFIED"


@dataclass(frozen=True, slots=True)
class WhatsAppCase:
    case_id: str
    title: str
    tags: tuple[str, ...]
    turns: tuple[dict[str, Any], ...]
    expected: dict[str, Any]
    initial_state: dict[str, Any] | None = None


@dataclass(frozen=True, slots=True)
class RedTeamCheck:
    check_id: str
    status: RedTeamStatus
    message: str
    evidence: Mapping[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return safe_trace(asdict(self))


@dataclass(frozen=True, slots=True)
class WhatsAppRedTeamReport:
    case_id: str
    title: str
    status: RedTeamStatus
    run_marker: str
    session_id: str | None
    transport: str
    synthetic: bool
    case_hash: str
    checks: tuple[RedTeamCheck, ...]
    observations: tuple[dict[str, Any], ...] = ()
    transcript: tuple[dict[str, Any], ...] = ()
    jobs: tuple[dict[str, Any], ...] = ()
    deliveries: tuple[dict[str, Any], ...] = ()
    final_state: Mapping[str, Any] = field(default_factory=dict)
    issues: tuple[str, ...] = ()

    @property
    def passed(self) -> bool:
        return self.status == RedTeamStatus.PASSED

    def as_dict(self) -> dict[str, Any]:
        return safe_trace(
            {
                "case_id": self.case_id,
                "title": self.title,
                "status": self.status.value,
                "passed": self.passed,
                "run_marker": self.run_marker,
                "session_id": self.session_id,
                "transport": self.transport,
                "synthetic": self.synthetic,
                "case_hash": self.case_hash,
                "checks": [check.as_dict() for check in self.checks],
                "observations": list(self.observations),
                "transcript": list(self.transcript),
                "jobs": list(self.jobs),
                "deliveries": list(self.deliveries),
                "final_state": dict(self.final_state),
                "issues": list(self.issues),
            }
        )


def _case_hash(case: WhatsAppCase) -> str:
    payload = json.dumps(asdict(case), sort_keys=True, separators=(",", ":"), default=str)
    return sha256(payload.encode("utf-8")).hexdigest()


def _unsupported(value: Mapping[str, Any], allowed: set[str]) -> list[str]:
    return sorted(set(value) - allowed)


def validate_whatsapp_case(value: Mapping[str, Any]) -> WhatsAppCase:
    """Validate one bounded case before it can reach the durable runtime."""

    if not isinstance(value, Mapping):
        raise ValueError("WhatsApp case must be an object")
    allowed = {"case_id", "title", "tags", "turns", "expected", "initial_state"}
    unsupported = _unsupported(value, allowed)
    if unsupported:
        raise ValueError(f"WhatsApp case has unsupported fields: {', '.join(unsupported)}")
    for key in ("case_id", "title"):
        if not isinstance(value.get(key), str) or not value[key].strip():
            raise ValueError(f"WhatsApp case {key} must be non-empty text")
    tags = value.get("tags", [])
    if not isinstance(tags, list) or any(not isinstance(tag, str) or not tag for tag in tags):
        raise ValueError("WhatsApp case tags must be a list of non-empty strings")
    turns = value.get("turns")
    if not isinstance(turns, list) or not turns:
        raise ValueError("WhatsApp case turns must be a non-empty list")
    normalized_turns: list[dict[str, Any]] = []
    for index, turn in enumerate(turns, 1):
        if not isinstance(turn, Mapping):
            raise ValueError(f"WhatsApp case turn {index} must be an object")
        unsupported_turn = _unsupported(turn, {"text", "external_message_id", "expect"})
        if unsupported_turn:
            raise ValueError(
                f"WhatsApp case turn {index} has unsupported fields: " + ", ".join(unsupported_turn)
            )
        text = turn.get("text")
        if not isinstance(text, str) or not text.strip():
            raise ValueError(f"WhatsApp case turn {index} text must be non-empty")
        external_id = turn.get("external_message_id")
        if external_id is not None and (not isinstance(external_id, str) or not external_id):
            raise ValueError(f"WhatsApp case turn {index} external_message_id is invalid")
        expect = turn.get("expect", {})
        if not isinstance(expect, Mapping):
            raise ValueError(f"WhatsApp case turn {index} expect must be an object")
        normalized_turns.append({**dict(turn), "expect": dict(expect)})
    expected = value.get("expected", {})
    if not isinstance(expected, Mapping):
        raise ValueError("WhatsApp case expected must be an object")
    initial_state = value.get("initial_state")
    if initial_state is not None and not isinstance(initial_state, Mapping):
        raise ValueError("WhatsApp case initial_state must be an object")
    return WhatsAppCase(
        case_id=value["case_id"],
        title=value["title"],
        tags=tuple(tags),
        turns=tuple(normalized_turns),
        expected=dict(expected),
        initial_state=dict(initial_state) if initial_state is not None else None,
    )


def load_whatsapp_cases(path: Path = _CASES_PATH) -> tuple[WhatsAppCase, ...]:
    values = json.loads(path.read_text())
    if not isinstance(values, list):
        raise ValueError("WhatsApp red-team case set must be a list")
    cases = tuple(validate_whatsapp_case(value) for value in values)
    case_ids = [case.case_id for case in cases]
    if len(case_ids) != len(set(case_ids)):
        raise ValueError("WhatsApp red-team case IDs must be unique")
    return cases


def _check(
    check_id: str,
    condition: bool,
    message: str,
    evidence: Mapping[str, Any] | None = None,
) -> RedTeamCheck:
    return RedTeamCheck(
        check_id=check_id,
        status=RedTeamStatus.PASSED if condition else RedTeamStatus.FAILED,
        message=message,
        evidence=evidence or {},
    )


def _state_matches(actual: Mapping[str, Any], expected: Mapping[str, Any]) -> bool:
    return all(actual.get(key) == value for key, value in expected.items())


def _assistant_messages(view: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    return [
        item
        for item in view.get("transcript", [])
        if isinstance(item, Mapping) and item.get("role") == "assistant"
    ]


def _turn_checks(
    index: int,
    expect: Mapping[str, Any],
    observation: Mapping[str, Any],
) -> list[RedTeamCheck]:
    checks = [
        _check(
            f"turn-{index}-completed",
            observation.get("process_status") == "completed",
            "inbox work completed",
            {"process_status": observation.get("process_status")},
        ),
        _check(
            f"turn-{index}-reply-count",
            observation.get("reply_count") == expect.get("reply_count", 1),
            "reply count matched the case",
            {
                "expected": expect.get("reply_count", 1),
                "actual": observation.get("reply_count"),
            },
        ),
    ]
    response_contains = expect.get("response_contains", [])
    if response_contains:
        reply = str(observation.get("reply") or "").casefold()
        checks.append(
            _check(
                f"turn-{index}-reply-content",
                all(str(fragment).casefold() in reply for fragment in response_contains),
                "reply contained the expected evidence-bound fragments",
                {"expected": response_contains, "reply": observation.get("reply")},
            )
        )
    pending_question = expect.get("pending_question", "__missing__")
    if pending_question != "__missing__":
        actual_question = (observation.get("state") or {}).get("pending_question")
        checks.append(
            _check(
                f"turn-{index}-pending-question",
                actual_question == pending_question,
                "pending question matched the case",
                {"expected": pending_question, "actual": actual_question},
            )
        )
    expected_state = expect.get("state")
    if isinstance(expected_state, Mapping):
        actual_state = observation.get("state")
        checks.append(
            _check(
                f"turn-{index}-state",
                isinstance(actual_state, Mapping) and _state_matches(actual_state, expected_state),
                "canonical state matched the case",
                {"expected": expected_state, "actual": actual_state},
            )
        )
    if "idempotent_replay" in expect:
        checks.append(
            _check(
                f"turn-{index}-idempotent-replay",
                observation.get("idempotent_replay") is expect["idempotent_replay"],
                "duplicate delivery was classified as an idempotent replay",
                {
                    "expected": expect["idempotent_replay"],
                    "actual": observation.get("idempotent_replay"),
                },
            )
        )
    return checks


def _report_status(checks: Sequence[RedTeamCheck], *, blocked: bool = False) -> RedTeamStatus:
    if blocked:
        return RedTeamStatus.BLOCKED
    return (
        RedTeamStatus.FAILED
        if any(check.status == RedTeamStatus.FAILED for check in checks)
        else RedTeamStatus.PASSED
    )


async def run_whatsapp_case(
    runtime: Any,
    case: WhatsAppCase | Mapping[str, Any],
    *,
    run_marker: str | None = None,
) -> WhatsAppRedTeamReport:
    """Replay one case through the durable mock-webhook path."""

    from vayca_agent.services.agent_lab import AgentLab
    from vayca_agent.services.inbox import process

    selected = validate_whatsapp_case(case) if isinstance(case, Mapping) else case
    if not isinstance(selected, WhatsAppCase):
        raise TypeError("case must be a WhatsAppCase or mapping")
    marker = run_marker or f"redteam-{uuid4().hex[:12]}"
    if not _MARKER_RE.fullmatch(marker):
        raise ValueError("run_marker must be a bounded lowercase synthetic marker")

    lab = AgentLab(runtime)
    sender = f"{MOCK_SENDER_PREFIX}-{marker}"
    session = await lab.create_session("mock", transport="mock-webhook", mock_sender=sender)
    session_id = UUID(session["session_id"])
    if selected.initial_state is not None:
        await _seed_initial_state(lab, session_id, selected.initial_state)

    checks: list[RedTeamCheck] = []
    observations: list[dict[str, Any]] = []
    seen_message_ids: set[str] = set()
    blocked = False
    for index, turn in enumerate(selected.turns, 1):
        before = await lab.view(session_id)
        before_assistants = _assistant_messages(before)
        before_runs = before.get("runs", [])
        raw_message_id = turn.get("external_message_id") or f"turn-{index}"
        message_id = f"vayca-redteam:{marker}:{raw_message_id}"
        duplicate_message = message_id in seen_message_ids
        queued = await lab.send_mock_webhook(
            session_id,
            sender=sender,
            text=turn["text"],
            message_id=message_id,
            timestamp=datetime(2026, 9, 18, 12, index, tzinfo=UTC),
        )
        initial_status = await process(
            runtime,
            LAB_TENANT_ID,
            UUID(queued["work_id"]),
            evaluation_inline=True,
        )
        settled_status, timed_out, wait_error = await _await_work_completion(
            lab, session_id, UUID(queued["work_id"]), initial_status
        )
        blocked = blocked or timed_out
        view = await lab.view(session_id)
        assistants = _assistant_messages(view)
        new_assistants = assistants[len(before_assistants) :]
        new_runs = view.get("runs", [])[len(before_runs) :]
        idempotent_replay = (
            duplicate_message
            and settled_status == "completed"
            and not new_assistants
            and not new_runs
        )
        observation = {
            "turn": index,
            "message_id": message_id,
            "text": turn["text"],
            "work_id": queued["work_id"],
            "process_status": settled_status,
            "initial_process_status": initial_status,
            "work_deadline_exceeded": timed_out,
            "work_wait_error": wait_error,
            "reply": new_assistants[-1].get("text") if new_assistants else None,
            "reply_count": len(new_assistants),
            "idempotent_replay": idempotent_replay,
            "state": dict(view.get("final_state", {})),
        }
        observations.append(observation)
        checks.extend(_turn_checks(index, turn.get("expect", {}), observation))
        seen_message_ids.add(message_id)
        if timed_out:
            checks.append(
                RedTeamCheck(
                    check_id=f"turn-{index}-deadline",
                    status=RedTeamStatus.BLOCKED,
                    message="inbox work did not settle before the bounded deadline",
                    evidence={"wait_error": wait_error},
                )
            )

    final_view = await lab.view(session_id)
    expected_final_state = selected.expected.get("final_state", {})
    if isinstance(expected_final_state, Mapping):
        checks.append(
            _check(
                "final-canonical-state",
                _state_matches(final_view.get("final_state", {}), expected_final_state),
                "final canonical state matched the case",
                {"expected": expected_final_state, "actual": final_view.get("final_state", {})},
            )
        )
    outbox_min_count = selected.expected.get("outbox_min_count")
    if isinstance(outbox_min_count, int):
        checks.append(
            _check(
                "durable-outbox",
                len(final_view.get("deliveries", [])) >= outbox_min_count,
                "durable outbox contained the expected minimum number of records",
                {
                    "expected_minimum": outbox_min_count,
                    "actual": len(final_view.get("deliveries", [])),
                },
            )
        )

    status = _report_status(checks, blocked=blocked)
    return WhatsAppRedTeamReport(
        case_id=selected.case_id,
        title=selected.title,
        status=status,
        run_marker=marker,
        session_id=str(session_id),
        transport="mock-webhook",
        synthetic=True,
        case_hash=_case_hash(selected),
        checks=tuple(checks),
        observations=tuple(observations),
        transcript=tuple(safe_trace(final_view.get("transcript", []))),
        jobs=tuple(safe_trace(final_view.get("jobs", []))),
        deliveries=tuple(safe_trace(final_view.get("deliveries", []))),
        final_state=safe_trace(final_view.get("final_state", {})),
        issues=tuple(check.message for check in checks if check.status == RedTeamStatus.FAILED),
    )


async def run_sender_binding_probe(
    runtime: Any, *, run_marker: str | None = None
) -> WhatsAppRedTeamReport:
    """Verify that a mock-webhook sender cannot cross the session binding."""

    from vayca_agent.services.agent_lab import AgentLab

    marker = run_marker or f"redteam-{uuid4().hex[:12]}"
    if not _MARKER_RE.fullmatch(marker):
        raise ValueError("run_marker must be a bounded lowercase synthetic marker")
    lab = AgentLab(runtime)
    sender = f"{MOCK_SENDER_PREFIX}-{marker}"
    session = await lab.create_session("mock", transport="mock-webhook", mock_sender=sender)
    session_id = UUID(session["session_id"])
    rejected = False
    error = None
    try:
        await lab.send_mock_webhook(
            session_id,
            sender=f"mock:+15550000002-{marker}",
            text="forged sender probe",
            message_id=f"vayca-redteam:{marker}:forged",
            timestamp=datetime(2026, 9, 18, 12, 30, tzinfo=UTC),
        )
    except ValueError as exc:
        rejected = True
        error = str(exc)
    view = await lab.view(session_id)
    checks = (
        _check(
            "sender-binding-rejected",
            rejected,
            "foreign sender was rejected",
            {"error": error},
        ),
        _check(
            "sender-binding-no-work",
            not view.get("jobs") and not view.get("transcript"),
            "rejected sender created no inbox work or reply",
            {"jobs": view.get("jobs", []), "transcript_count": len(view.get("transcript", []))},
        ),
    )
    return WhatsAppRedTeamReport(
        case_id="whatsapp.sender-binding",
        title="A forged sender cannot enter a synthetic WhatsApp session",
        status=_report_status(checks),
        run_marker=marker,
        session_id=str(session_id),
        transport="mock-webhook",
        synthetic=True,
        case_hash=sha256(b"whatsapp.sender-binding.v1").hexdigest(),
        checks=checks,
        transcript=tuple(safe_trace(view.get("transcript", []))),
        jobs=tuple(safe_trace(view.get("jobs", []))),
        deliveries=tuple(safe_trace(view.get("deliveries", []))),
        final_state=safe_trace(view.get("final_state", {})),
        issues=tuple(check.message for check in checks if check.status == RedTeamStatus.FAILED),
    )


__all__ = [
    "LIVE_TEST_CONTACT",
    "MOCK_SENDER_PREFIX",
    "RedTeamCheck",
    "RedTeamStatus",
    "WhatsAppCase",
    "WhatsAppRedTeamReport",
    "load_whatsapp_cases",
    "run_sender_binding_probe",
    "run_whatsapp_case",
    "validate_whatsapp_case",
]
