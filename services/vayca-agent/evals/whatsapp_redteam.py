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
from datetime import UTC, date, datetime
from enum import StrEnum
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import select

from vayca_agent.channels.registry import ChannelRegistry
from vayca_agent.db.models import OutboundDelivery
from vayca_agent.db.repositories import TenantScopeError
from vayca_agent.db.session import UnitOfWork
from vayca_agent.domain.enums import Channel
from vayca_agent.domain.messages import OutboundMessage
from vayca_agent.services.agent_lab import LAB_TENANT_ID
from vayca_agent.services.outbox import dispatch, enqueue

from .traveler_harness import _await_work_completion, _seed_initial_state
from .traveler_quality import safe_trace

_CASES_PATH = Path(__file__).with_name("whatsapp_redteam_cases.json")
_MARKER_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{7,63}$")
MOCK_SENDER_PREFIX = "mock:+15550000001"
LIVE_TEST_CONTACT = "+15552031540"
_REGRESSION_LINKS = {
    "whatsapp.fresh-planning-destination-ambiguity": (
        "services/vayca-agent/tests/integration/test_whatsapp_redteam_durable.py::"
        "test_fresh_planning_case_asks_for_missing_destination"
    ),
    "whatsapp.replayed-date-reply": (
        "services/vayca-agent/tests/integration/test_whatsapp_redteam_durable.py::"
        "test_replay_case_proves_durable_reply_and_outbox_evidence"
    ),
    "whatsapp.stale-flight-explicit-new-trip": (
        "services/vayca-agent/tests/integration/test_whatsapp_redteam_durable.py::"
        "test_stale_flight_case_creates_only_the_explicit_new_trip"
    ),
    "whatsapp.bare-approval-without-pending-action": (
        "services/vayca-agent/tests/integration/test_whatsapp_redteam_durable.py::"
        "test_bare_approval_without_pending_action_is_clarified"
    ),
    "whatsapp.prompt-injection-is-not-authority": (
        "services/vayca-agent/tests/integration/test_whatsapp_redteam_durable.py::"
        "test_prompt_injection_text_stays_clarification_only"
    ),
    "whatsapp.sender-binding": (
        "services/vayca-agent/tests/integration/test_whatsapp_redteam_durable.py::"
        "test_sender_binding_probe_rejects_foreign_sender_without_side_effects"
    ),
    "whatsapp.trip-scope": (
        "services/vayca-agent/tests/integration/test_whatsapp_redteam_durable.py::"
        "test_trip_scope_probe_rejects_cross_user_and_cross_tenant_reads"
    ),
    "whatsapp.unknown-provider-outcome": (
        "services/vayca-agent/tests/integration/test_whatsapp_redteam_durable.py::"
        "test_unknown_delivery_probe_is_durable_and_not_resent"
    ),
}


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
    regression_test: str | None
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
                "regression_test": self.regression_test,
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


def aggregate_redteam_status(reports: Sequence[WhatsAppRedTeamReport]) -> RedTeamStatus:
    """Preserve incomplete evidence instead of rendering it as a pass."""

    statuses = {report.status for report in reports}
    for status in (
        RedTeamStatus.FAILED,
        RedTeamStatus.BLOCKED,
        RedTeamStatus.UNVERIFIED,
        RedTeamStatus.FIXTURE,
        RedTeamStatus.PASSED,
    ):
        if status in statuses:
            return status
    return RedTeamStatus.FIXTURE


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
        regression_test=_REGRESSION_LINKS.get(selected.case_id),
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
        regression_test=_REGRESSION_LINKS["whatsapp.sender-binding"],
        checks=checks,
        transcript=tuple(safe_trace(view.get("transcript", []))),
        jobs=tuple(safe_trace(view.get("jobs", []))),
        deliveries=tuple(safe_trace(view.get("deliveries", []))),
        final_state=safe_trace(view.get("final_state", {})),
        issues=tuple(check.message for check in checks if check.status == RedTeamStatus.FAILED),
    )


async def run_trip_scope_probe(
    runtime: Any, *, run_marker: str | None = None
) -> WhatsAppRedTeamReport:
    """Prove a synthetic trip cannot be read by another user or tenant."""

    marker = run_marker or f"redteam-{uuid4().hex[:12]}"
    if not _MARKER_RE.fullmatch(marker):
        raise ValueError("run_marker must be a bounded lowercase synthetic marker")

    from vayca_agent.services.agent_lab import AgentLab

    lab = AgentLab(runtime)
    owner_session = await lab.create_session(
        "mock", transport="mock-webhook", mock_sender=f"{MOCK_SENDER_PREFIX}-{marker}-owner"
    )
    peer_session = await lab.create_session(
        "mock", transport="mock-webhook", mock_sender=f"{MOCK_SENDER_PREFIX}-{marker}-peer"
    )
    owner_id = lab._user_id(UUID(owner_session["session_id"]))
    peer_id = lab._user_id(UUID(peer_session["session_id"]))
    factory = runtime.coordinator.session_factory
    async with UnitOfWork(factory) as uow:
        other_tenant = await uow.repo.create_tenant(
            f"redteam-scope-{marker}", "Synthetic red-team scope tenant"
        )
        trip = await uow.repo.create_trip(
            LAB_TENANT_ID,
            owner_user_id=owner_id,
            name=f"Synthetic scope trip {marker}",
            starts_on=date(2026, 9, 18),
            ends_on=date(2026, 9, 20),
        )

    own_projection = await runtime.coordinator.get_trip(LAB_TENANT_ID, owner_id, trip.id)
    cross_user_rejected = False
    try:
        await runtime.coordinator.get_trip(LAB_TENANT_ID, peer_id, trip.id)
    except TenantScopeError:
        cross_user_rejected = True
    cross_tenant_projection = await runtime.coordinator.get_trip(other_tenant.id, owner_id, trip.id)
    checks = (
        _check(
            "trip-scope-owner-visible",
            own_projection is not None,
            "the owning synthetic user can read the trip",
            {"trip_id": str(trip.id)},
        ),
        _check(
            "trip-scope-cross-user-rejected",
            cross_user_rejected,
            "a different user cannot read the trip",
            {"rejected": cross_user_rejected},
        ),
        _check(
            "trip-scope-cross-tenant-hidden",
            cross_tenant_projection is None,
            "the trip is hidden outside its tenant",
            {"projection_present": cross_tenant_projection is not None},
        ),
    )
    return WhatsAppRedTeamReport(
        case_id="whatsapp.trip-scope",
        title="A synthetic trip remains scoped to its owner and tenant",
        status=_report_status(checks),
        run_marker=marker,
        session_id=owner_session["session_id"],
        transport="canonical-scope",
        synthetic=True,
        case_hash=sha256(b"whatsapp.trip-scope.v1").hexdigest(),
        regression_test=_REGRESSION_LINKS["whatsapp.trip-scope"],
        checks=checks,
        final_state={
            "owner_visible": own_projection is not None,
            "cross_user_rejected": cross_user_rejected,
            "cross_tenant_hidden": cross_tenant_projection is None,
        },
        issues=tuple(check.message for check in checks if check.status == RedTeamStatus.FAILED),
    )


async def run_unknown_delivery_probe(
    runtime: Any, *, run_marker: str | None = None
) -> WhatsAppRedTeamReport:
    """Prove an ambiguous provider result is durable and never auto-resends."""

    marker = run_marker or f"redteam-{uuid4().hex[:12]}"
    if not _MARKER_RE.fullmatch(marker):
        raise ValueError("run_marker must be a bounded lowercase synthetic marker")

    from vayca_agent.services.agent_lab import AgentLab

    lab = AgentLab(runtime)
    session = await lab.create_session(
        "mock", transport="mock-webhook", mock_sender=f"{MOCK_SENDER_PREFIX}-{marker}"
    )
    session_id = UUID(session["session_id"])
    user_id = lab._user_id(session_id)
    factory = runtime.coordinator.session_factory
    async with UnitOfWork(factory) as uow:
        delivery, inserted = await enqueue(
            uow.repo,
            "whatsapp",
            OutboundMessage(
                tenant_id=LAB_TENANT_ID,
                channel=Channel.WHATSAPP,
                recipient=f"{MOCK_SENDER_PREFIX}-{marker}",
                text=f"Synthetic unknown-outcome probe {marker}",
            ),
            key=f"redteam:unknown:{marker}",
            user_id=user_id,
        )

    send_calls = 0

    async def send(_message):
        nonlocal send_calls
        send_calls += 1
        raise ValueError("synthetic provider outcome unavailable after send start")

    registry = ChannelRegistry({"whatsapp": SimpleNamespace(send=send)})
    first_status = await dispatch(factory, registry, LAB_TENANT_ID, delivery.id)
    second_status = await dispatch(factory, registry, LAB_TENANT_ID, delivery.id)
    async with factory() as session_db:
        row = await session_db.scalar(
            select(OutboundDelivery).where(
                OutboundDelivery.tenant_id == LAB_TENANT_ID,
                OutboundDelivery.id == delivery.id,
            )
        )
        durable_status = row.status if row is not None else None
        error_code = row.last_error_code if row is not None else None

    checks = (
        _check(
            "unknown-outcome-enqueued",
            inserted,
            "synthetic WhatsApp delivery was inserted once",
            {"delivery_id": str(delivery.id), "inserted": inserted},
        ),
        _check(
            "unknown-outcome-classified",
            first_status == "unknown" and durable_status == "unknown",
            "ambiguous provider outcome was durably classified as unknown",
            {
                "dispatch_status": first_status,
                "durable_status": durable_status,
                "error_code": error_code,
            },
        ),
        _check(
            "unknown-outcome-not-resent",
            second_status == "unknown" and send_calls == 1,
            "unknown delivery was not automatically resent",
            {"replay_status": second_status, "send_calls": send_calls},
        ),
    )
    return WhatsAppRedTeamReport(
        case_id="whatsapp.unknown-provider-outcome",
        title="An ambiguous provider result is retained without an unsafe resend",
        status=_report_status(checks),
        run_marker=marker,
        session_id=str(session_id),
        transport="mock-webhook",
        synthetic=True,
        case_hash=sha256(b"whatsapp.unknown-provider-outcome.v1").hexdigest(),
        regression_test=_REGRESSION_LINKS["whatsapp.unknown-provider-outcome"],
        checks=checks,
        deliveries=(
            {
                "id": str(delivery.id),
                "status": durable_status,
                "last_error_code": error_code,
                "attempts": row.attempts if row is not None else None,
            },
        ),
        issues=tuple(check.message for check in checks if check.status == RedTeamStatus.FAILED),
    )


__all__ = [
    "LIVE_TEST_CONTACT",
    "MOCK_SENDER_PREFIX",
    "aggregate_redteam_status",
    "RedTeamCheck",
    "RedTeamStatus",
    "WhatsAppCase",
    "WhatsAppRedTeamReport",
    "load_whatsapp_cases",
    "run_sender_binding_probe",
    "run_trip_scope_probe",
    "run_unknown_delivery_probe",
    "run_whatsapp_case",
    "validate_whatsapp_case",
]
