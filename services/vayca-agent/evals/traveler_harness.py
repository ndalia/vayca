"""Replay durable traveler conversations against the real private intake path."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, field
from datetime import UTC, date, datetime
from hashlib import sha256
from pathlib import Path
from time import monotonic
from typing import Any, Literal
from uuid import UUID

from vayca_agent.services.conversation_state import state_diff as _state_diff

from .traveler_quality import (
    TRAVELER_EXPECTED_FIELDS,
    TRAVELER_TURN_EXPECTED_FIELDS,
    TRAVELER_TURN_FIELDS,
    judge_quality,
    quality_gate,
    sanitize_trace,
)
from .traveler_quality import (
    safe_trace as _safe_trace,
)

_GOLDEN_PATH = Path(__file__).with_name("traveler_golden.json")
_QUALITY_CACHE: dict[str, dict[str, Any]] = {}
ExecutionMode = Literal["mock", "live"]


@dataclass(frozen=True, slots=True)
class TravelerCase:
    case_id: str
    title: str
    tags: tuple[str, ...]
    turns: tuple[dict[str, Any], ...]
    expected: dict[str, Any]
    initial_state: dict[str, Any] | None = None


@dataclass(frozen=True, slots=True)
class TurnObservation:
    input: str
    route_decision: dict[str, Any]
    pending_flow: dict[str, Any] | None
    response: str | None
    state_before: dict[str, Any]
    state_after: dict[str, Any]
    state_diff: dict[str, Any]
    tool_calls: list[dict[str, Any]]
    provider_calls: int | None
    delivery_count: int
    latency_ms: int
    cost: str | None
    run_steps: list[dict[str, Any]] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class TravelerReport:
    case_id: str
    title: str
    passed: bool
    observations: tuple[dict[str, Any], ...]
    final_state: dict[str, Any]
    issues: tuple[str, ...] = ()
    status: str = "passed"
    hard_checks: tuple[dict[str, Any], ...] = ()
    quality: dict[str, Any] | None = None
    pairwise: dict[str, Any] | None = None
    judge_cache_key: str | None = None
    candidate_version: str = "working-tree"
    policy_version: str = "traveler-policy-v1"
    execution_mode: ExecutionMode = "mock"
    judge_present: bool = False
    suite_id: str = "traveler-protected"
    case_hash: str = ""
    source_session_id: str | None = None

    @property
    def hard_passed(self) -> bool:
        """Authoritative invariant result; semantic issues never participate."""

        return bool(self.hard_checks) and all(
            isinstance(check, Mapping) and check.get("passed") is True for check in self.hard_checks
        )

    def as_dict(self) -> dict[str, Any]:
        result = asdict(self)
        result["hard_passed"] = self.hard_passed
        return result


def _case_payload(case: TravelerCase | Mapping[str, Any]) -> dict[str, Any]:
    if isinstance(case, TravelerCase):
        return {
            "case_id": case.case_id,
            "title": case.title,
            "tags": list(case.tags),
            "turns": list(case.turns),
            "expected": case.expected,
            "initial_state": case.initial_state,
        }
    if isinstance(case, Mapping):
        return dict(case)
    raise TypeError("case must be a TravelerCase or mapping")


def case_hash(case: TravelerCase | Mapping[str, Any]) -> str:
    """Hash the complete normalized case fixture, including turns and expected state."""

    payload = _case_payload(case)
    return sha256(
        json.dumps(
            payload, default=str, ensure_ascii=False, sort_keys=True, separators=(",", ":")
        ).encode("utf-8")
    ).hexdigest()


def safe_trace(value: Any) -> Any:
    """Return a Git/export-safe trace without relying on synthetic provenance flags."""

    return _safe_trace(value)


def _unsupported(value: Mapping[str, Any], allowed: set[str] | frozenset[str]) -> list[str]:
    return sorted(set(value) - set(allowed))


def _validate_initial_state(value: Any) -> None:
    if not isinstance(value, Mapping):
        raise ValueError("traveler case initial_state must be an object")
    if _unsupported(value, {"seed", "trip", "flight"}):
        fields = ", ".join(_unsupported(value, {"seed", "trip", "flight"}))
        raise ValueError(f"traveler case initial_state has unsupported fields: {fields}")
    if value.get("seed") != "stale_flight_assignment":
        raise ValueError("traveler case initial_state seed is unsupported")
    for key in ("trip", "flight"):
        item = value.get(key)
        if not isinstance(item, Mapping):
            raise ValueError(f"traveler case initial_state.{key} must be an object")
    trip = value["trip"]
    trip_fields = {"name", "destination", "starts_on", "ends_on"}
    unsupported_trip = _unsupported(trip, trip_fields)
    if unsupported_trip:
        raise ValueError(
            "traveler case initial_state.trip has unsupported fields: "
            + ", ".join(unsupported_trip)
        )
    for key in trip_fields:
        if not isinstance(trip.get(key), str) or not trip[key].strip():
            raise ValueError(f"traveler case initial_state.trip.{key} must be non-empty text")
    try:
        starts_on = date.fromisoformat(trip["starts_on"])
        ends_on = date.fromisoformat(trip["ends_on"])
    except (TypeError, ValueError) as exc:
        raise ValueError("traveler case initial_state trip dates must be ISO dates") from exc
    if ends_on < starts_on:
        raise ValueError("traveler case initial_state trip ends_on precedes starts_on")

    flight = value["flight"]
    flight_fields = {
        "external_id",
        "departure_airport",
        "arrival_airport",
        "departure_date",
    }
    unsupported_flight = _unsupported(flight, flight_fields)
    if unsupported_flight:
        raise ValueError(
            "traveler case initial_state.flight has unsupported fields: "
            + ", ".join(unsupported_flight)
        )
    for key in flight_fields:
        if not isinstance(flight.get(key), str) or not flight[key].strip():
            raise ValueError(f"traveler case initial_state.flight.{key} must be non-empty text")
    if any(
        len(flight[key]) != 3 or not flight[key].isalpha()
        for key in ("departure_airport", "arrival_airport")
    ):
        raise ValueError("traveler case initial_state flight airports must be three letters")
    try:
        date.fromisoformat(flight["departure_date"])
    except (TypeError, ValueError) as exc:
        raise ValueError(
            "traveler case initial_state flight departure_date must be ISO date"
        ) from exc


def validate_traveler_case(value: Mapping[str, Any]) -> TravelerCase:
    """Validate one Git-ready traveler case without a temporary file or model call."""

    if not isinstance(value, Mapping):
        raise ValueError("traveler case must be an object")
    required = {"case_id", "title", "turns", "expected"}
    missing = sorted(required - set(value))
    if missing:
        raise ValueError(f"traveler case is missing fields: {', '.join(missing)}")
    unsupported = _unsupported(
        value, {"case_id", "title", "tags", "turns", "expected", "initial_state"}
    )
    if unsupported:
        raise ValueError(f"traveler case has unsupported fields: {', '.join(unsupported)}")
    if not isinstance(value["case_id"], str) or not value["case_id"].strip():
        raise ValueError("traveler case case_id must be non-empty text")
    if not isinstance(value["title"], str) or not value["title"].strip():
        raise ValueError("traveler case title must be non-empty text")
    tags = value.get("tags", [])
    if not isinstance(tags, (list, tuple)) or any(not isinstance(tag, str) for tag in tags):
        raise ValueError("traveler case tags must be a list of strings")
    turns = value["turns"]
    if not isinstance(turns, list):
        raise ValueError("traveler case turns must be a list")
    normalized_turns: list[dict[str, Any]] = []
    for index, turn in enumerate(turns, 1):
        if not isinstance(turn, Mapping):
            raise ValueError(f"traveler case turn {index} must be an object")
        unsupported_turn = _unsupported(turn, TRAVELER_TURN_FIELDS)
        if unsupported_turn:
            raise ValueError(
                f"traveler case turn {index} has unsupported fields: {', '.join(unsupported_turn)}"
            )
        text = turn.get("text")
        if not isinstance(text, str) or not text.strip():
            raise ValueError(f"traveler case turn {index} is missing text")
        if "external_message_id" in turn and (
            not isinstance(turn["external_message_id"], str)
            or not turn["external_message_id"].strip()
        ):
            raise ValueError(
                f"traveler case turn {index} external_message_id must be non-empty text"
            )
        expected = turn.get("expect", {})
        if not isinstance(expected, Mapping):
            raise ValueError(f"traveler case turn {index} expect must be an object")
        unsupported_expected = _unsupported(expected, TRAVELER_TURN_EXPECTED_FIELDS)
        if unsupported_expected:
            raise ValueError(
                f"traveler case turn {index} has unsupported expected fields: "
                f"{', '.join(unsupported_expected)}"
            )
        normalized_turns.append({**dict(turn), "expect": dict(expected)})
    expected = value["expected"]
    if not isinstance(expected, Mapping):
        raise ValueError("traveler case expected must be an object")
    unsupported_expected = _unsupported(expected, TRAVELER_EXPECTED_FIELDS)
    if unsupported_expected:
        raise ValueError(
            f"traveler case has unsupported expected fields: {', '.join(unsupported_expected)}"
        )
    initial_state = value.get("initial_state")
    if initial_state is not None:
        _validate_initial_state(initial_state)
    return TravelerCase(
        case_id=value["case_id"],
        title=value["title"],
        tags=tuple(tags),
        turns=tuple(normalized_turns),
        expected=dict(expected),
        initial_state=dict(initial_state) if isinstance(initial_state, Mapping) else None,
    )


def load_traveler_cases(path: Path = _GOLDEN_PATH) -> tuple[TravelerCase, ...]:
    values = json.loads(path.read_text())
    if not isinstance(values, list):
        raise ValueError("traveler golden set must be a list")
    cases = tuple(validate_traveler_case(value) for value in values)
    case_ids = [case.case_id for case in cases]
    if len(case_ids) != len(set(case_ids)):
        raise ValueError("traveler golden set case IDs must be unique")
    return cases


async def _load_run_detail(
    runtime: Any,
    lab: Any,
    session_id: UUID,
    run_summary: Mapping[str, Any] | None,
) -> Mapping[str, Any] | None:
    if not isinstance(run_summary, Mapping):
        return None
    if isinstance(run_summary.get("steps"), list) and all(
        not isinstance(step, Mapping) or "input_state" in step or "output_state" in step
        for step in run_summary["steps"]
    ):
        return run_summary
    raw_run_id = run_summary.get("run_id") or run_summary.get("id")
    try:
        run_id = UUID(str(raw_run_id))
    except (TypeError, ValueError, AttributeError):
        return run_summary
    coordinator = getattr(runtime, "coordinator", None)
    owners = []
    for owner in (runtime, coordinator, getattr(lab, "coordinator", None)):
        if owner is not None and all(owner is not item for item in owners):
            owners.append(owner)
    user_id = lab._user_id(session_id)
    for owner in owners:
        getter = getattr(owner, "get_agent_run", None)
        if not callable(getter):
            continue
        detail = await getter(_lab_tenant_id(), user_id, run_id)
        if isinstance(detail, Mapping):
            return detail
    return run_summary


def _lab_tenant_id() -> UUID:
    from vayca_agent.services.agent_lab import LAB_TENANT_ID

    return LAB_TENANT_ID


_WORK_COMPLETION_DEADLINE_SECONDS = 30.0
_WORK_POLL_SECONDS = 0.1


def _work_needs_wait(status: Any) -> bool:
    normalized = str(status or "").casefold().replace("-", "_")
    return normalized in {"pending", "running", "evaluation_owned"} or (
        "claim" in normalized and "conflict" in normalized
    )


async def _await_work_completion(
    lab: Any,
    session_id: UUID,
    work_id: UUID,
    status: Any,
    *,
    deadline_seconds: float = _WORK_COMPLETION_DEADLINE_SECONDS,
) -> tuple[str, bool, str | None]:
    """Wait for a raced worker claim, reporting a deadline as blocked evidence."""

    observed_status = str(status) if status is not None else ""
    if not _work_needs_wait(observed_status):
        return observed_status, False, None
    deadline = monotonic() + deadline_seconds
    last_error: str | None = None
    while monotonic() < deadline:
        await asyncio.sleep(min(_WORK_POLL_SECONDS, max(0.0, deadline - monotonic())))
        try:
            job = await lab.job(session_id, work_id)
        except Exception as exc:  # A bounded poll must remain visible as a blocked run.
            last_error = str(exc)
            continue
        next_status = job.get("status") if isinstance(job, Mapping) else None
        if not isinstance(next_status, str) or not next_status:
            last_error = "work status poll returned no status"
            continue
        observed_status = next_status
        if not _work_needs_wait(observed_status):
            return observed_status, False, last_error
    return "blocked", True, last_error


async def _seed_initial_state(
    lab: Any, session_id: UUID, initial_state: Mapping[str, Any] | None
) -> None:
    """Seed only the bounded durable state used by protected stale-flight fixtures."""

    if initial_state is None:
        return
    _validate_initial_state(initial_state)
    from vayca_agent.domain.enums import Channel, TripItemKind
    from vayca_agent.domain.messages import IncomingEnvelope, MessageAttachment
    from vayca_agent.services.agent_lab import LAB_PROVIDER
    from vayca_agent.services.reservation_extractor import ReservationExtraction

    user_id = lab._user_id(session_id)
    thread_id = lab._thread_id(session_id)
    trip_values = initial_state["trip"]
    flight_values = initial_state["flight"]
    async with lab._uow() as uow:
        await uow.repo.create_trip(
            _lab_tenant_id(),
            owner_user_id=user_id,
            name=trip_values["name"],
            destination=trip_values["destination"],
            starts_on=date.fromisoformat(trip_values["starts_on"]),
            ends_on=date.fromisoformat(trip_values["ends_on"]),
        )
    envelope = IncomingEnvelope(
        tenant_id=_lab_tenant_id(),
        user_id=user_id,
        channel=Channel.APP,
        provider=LAB_PROVIDER,
        external_message_id=f"traveler-seed:{session_id}:{flight_values['external_id']}",
        external_thread_id=thread_id,
        sender=str(user_id),
        recipients=[],
        text="",
        timestamp=datetime.now(UTC),
        metadata={
            "conversation_id": str(session_id),
            "agent_lab_session_id": str(session_id),
            "agent_lab_seed": initial_state["seed"],
        },
    )
    row, inserted = await lab.coordinator.persist_message(envelope, thread_id=thread_id)
    if not inserted:
        raise RuntimeError("traveler initial-state seed message already exists")
    await lab.coordinator.record_attachment_extraction(
        envelope,
        row.id,
        0,
        MessageAttachment(filename="flight.jpg", content_type="image/jpeg"),
        ReservationExtraction(
            kind=TripItemKind.FLIGHT,
            external_id=flight_values["external_id"],
            departure_airport=flight_values["departure_airport"],
            arrival_airport=flight_values["arrival_airport"],
            departure_date=date.fromisoformat(flight_values["departure_date"]),
        ),
    )


def _run_projection(
    run_summary: Mapping[str, Any] | None,
    run_detail: Mapping[str, Any] | None,
) -> dict[str, Any] | None:
    if isinstance(run_detail, Mapping) and isinstance(run_detail.get("run"), Mapping):
        return dict(run_detail["run"])
    if isinstance(run_detail, Mapping):
        return dict(run_detail)
    return dict(run_summary) if isinstance(run_summary, Mapping) else None


def _run_steps(run_detail: Mapping[str, Any] | None) -> list[dict[str, Any]]:
    if not isinstance(run_detail, Mapping):
        return []
    steps = run_detail.get("steps")
    if isinstance(steps, list):
        return [dict(step) for step in steps if isinstance(step, Mapping)]
    return []


def _tool_observations(steps: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Project only tool observations recorded by AgentStep/run.steps."""

    calls: list[dict[str, Any]] = []
    for step in steps:
        if not isinstance(step, Mapping):
            continue
        output = step.get("output_state")
        raw_calls = output.get("tool_calls") if isinstance(output, Mapping) else None
        if isinstance(raw_calls, list) and raw_calls:
            for raw_call in raw_calls:
                if isinstance(raw_call, Mapping):
                    call = dict(raw_call)
                else:
                    call = {"name": str(raw_call)}
                name = call.get("name") or call.get("tool") or call.get("tool_name")
                if not name and step.get("tool_name"):
                    call["name"] = str(step["tool_name"])
                if step.get("sequence") is not None:
                    call.setdefault("step_sequence", step["sequence"])
                calls.append(call)
            continue
        kind = str(step.get("kind") or "").casefold()
        name = step.get("tool_name")
        if not name and isinstance(output, Mapping):
            name = output.get("tool_name")
        if name or kind in {"tool", "tool_call", "tool_result"}:
            call = {
                "name": str(name) if name else None,
                "tool": str(name) if name else None,
                "kind": step.get("kind"),
                "sequence": step.get("sequence"),
                "outcome_type": step.get("outcome_type"),
            }
            if "input_state" in step:
                call["input_state"] = step["input_state"]
            if "output_state" in step:
                call["output_state"] = step["output_state"]
            calls.append(call)
    return calls


def _model_call_count(
    run_summary: Mapping[str, Any] | None,
    run_detail: Mapping[str, Any] | None,
    steps: Sequence[Mapping[str, Any]],
) -> int | None:
    if steps:
        return sum(str(step.get("kind") or "").casefold() == "model_call" for step in steps)
    for source in (run_detail, run_summary):
        if not isinstance(source, Mapping):
            continue
        calls = source.get("model_calls")
        if isinstance(calls, list):
            return len(calls)
        if type(calls) is int:
            return calls
    return None


def _suite_id(case: TravelerCase) -> str:
    return (
        "traveler-holdout"
        if "holdout" in {tag.casefold() for tag in case.tags}
        or case.case_id.casefold().startswith("traveler-holdout")
        else "traveler-protected"
    )


async def replay_traveler_case(
    runtime: Any,
    case: TravelerCase,
    *,
    mode: ExecutionMode = "mock",
    judge_provider: Any | None = None,
    calibration_ok: bool | None = None,
    candidate_version: str = "working-tree",
    policy_version: str = "traveler-policy-v1",
) -> TravelerReport:
    """Run one golden conversation and retain enough evidence to diagnose a failure."""

    if mode not in {"mock", "live"}:
        raise ValueError("mode must be mock or live")
    if calibration_ok is not None and type(calibration_ok) is not bool:
        raise ValueError("calibration_ok must be a server-derived boolean or None")
    if not isinstance(case, TravelerCase):
        case = validate_traveler_case(case)

    from vayca_agent.services.agent_lab import AgentLab
    from vayca_agent.services.inbox import process

    lab = AgentLab(runtime)
    session = await lab.create_session(mode)
    session_id = UUID(session["session_id"])
    await _seed_initial_state(lab, session_id, case.initial_state)
    observations: list[dict[str, Any]] = []
    assistant_count = 0
    seen_external_message_ids: set[str] = set()
    work_blocked = False

    for index, turn in enumerate(case.turns, 1):
        text = turn["text"]
        external_message_id = turn.get("external_message_id")
        duplicate_message = (
            isinstance(external_message_id, str)
            and external_message_id in seen_external_message_ids
        )
        before = await lab.view(session_id)
        before_runs = before.get("runs", []) if isinstance(before, Mapping) else []
        before_run_ids = {
            str(item.get("run_id") or item.get("id"))
            for item in before_runs
            if isinstance(item, Mapping) and (item.get("run_id") or item.get("id"))
        }
        queued = await lab.send_message(
            session_id,
            text,
            external_message_id=(
                str(turn["external_message_id"])
                if turn.get("external_message_id") is not None
                else None
            ),
            evaluation_inline=True,
        )
        work_id = UUID(queued["work_id"])
        initial_process_status = await process(
            runtime, _lab_tenant_id(), work_id, evaluation_inline=True
        )
        process_status, timed_out, wait_error = await _await_work_completion(
            lab, session_id, work_id, initial_process_status
        )
        work_blocked = work_blocked or timed_out
        view = await lab.view(session_id)
        assistants = [
            item
            for item in view.get("transcript", [])
            if isinstance(item, Mapping) and item.get("role") == "assistant"
        ]
        new_assistants = assistants[assistant_count:]
        assistant_count = len(assistants)
        current_runs = view.get("runs", []) if isinstance(view, Mapping) else []
        new_runs = [
            item
            for item in current_runs
            if isinstance(item, Mapping)
            and str(item.get("run_id") or item.get("id")) not in before_run_ids
        ]
        if not new_runs and current_runs and len(current_runs) > len(before_runs):
            new_runs = [current_runs[-1]]
        last_run = new_runs[-1] if new_runs else None
        run_detail = await _load_run_detail(runtime, lab, session_id, last_run)
        steps = _run_steps(run_detail)
        run_projection = _run_projection(last_run, run_detail)
        prior_run_id = next(
            (
                str(observation["run"].get("run_id") or observation["run"].get("id"))
                for observation in reversed(observations)
                if isinstance(observation.get("run"), Mapping)
                and (observation["run"].get("run_id") or observation["run"].get("id"))
            ),
            None,
        )
        idempotent_replay = (
            duplicate_message
            and process_status == "completed"
            and not new_assistants
            and not new_runs
            and prior_run_id is not None
        )
        provider_calls = _model_call_count(last_run, run_detail, steps)
        if idempotent_replay:
            provider_calls = 0
        estimated_cost = run_projection.get("estimated_cost") if run_projection else None
        if idempotent_replay:
            estimated_cost = "0"
        unknown_cost = estimated_cost is None or (
            isinstance(estimated_cost, str) and estimated_cost.casefold() == "none"
        )
        cost_status = (
            "unavailable"
            if unknown_cost
            else (run_projection.get("cost_status") if run_projection else None) or "estimated"
        )
        state_before = dict(before.get("final_state", {}))
        state_after = dict(view.get("final_state", {}))
        observations.append(
            {
                "turn": index,
                "text": text,
                "work_id": queued["work_id"],
                "process_status": process_status,
                "initial_process_status": initial_process_status,
                "work_deadline_exceeded": timed_out,
                "work_wait_error": wait_error,
                "reply": new_assistants[-1].get("text") if new_assistants else None,
                "reply_count": len(new_assistants),
                "question_keys": [
                    item.get("question_key") for item in new_assistants if item.get("question_key")
                ],
                "before_state": state_before,
                "state": state_after,
                "run": run_projection,
                "idempotent_replay": idempotent_replay,
                "duplicate_of_run_id": prior_run_id,
                "run_steps": steps,
                "route_decision": {"route": "duplicate_replay", "handler": "no_dispatch"}
                if idempotent_replay
                else (run_projection or {}).get("routing_decision", {}),
                "pending_flow": state_after.get("pending_flow"),
                "state_diff": _state_diff(state_before, state_after),
                "tool_calls": _tool_observations(steps),
                "provider_calls": provider_calls,
                "delivery_count": len(new_assistants),
                "latency_ms": int((run_projection or {}).get("latency_ms", 0) or 0),
                "cost": None if unknown_cost else str(estimated_cost),
                "cost_status": cost_status,
            }
        )
        if isinstance(external_message_id, str):
            seen_external_message_ids.add(external_message_id)

    final_view = await lab.view(session_id)
    final_state = dict(final_view.get("final_state", {}))
    from .traveler_quality import hard_checks as build_hard_checks

    checks = build_hard_checks(case, observations, final_state, mode=mode)
    hard_passed = bool(checks) and all(check.get("passed") is True for check in checks)
    issues = [check["message"] for check in checks if not check.get("passed")]
    quality = None
    judge_cache_key = None
    judge_status = None
    judge_present = judge_provider is not None
    if judge_present:
        trace = sanitize_trace(
            {
                "case_id": case.case_id,
                "observations": observations,
                "final_state": final_state,
            }
        )
        payload = {
            "case_id": case.case_id,
            "trace": trace,
            "expected": sanitize_trace(case.expected),
            "candidate_version": candidate_version,
            "policy_version": policy_version,
            "model": getattr(judge_provider, "model", None),
        }
        judge_cache_key = sha256(
            json.dumps(payload, default=str, sort_keys=True).encode("utf-8")
        ).hexdigest()
        quality = _QUALITY_CACHE.get(judge_cache_key)
        if quality is None:
            try:
                quality = await judge_quality(judge_provider, trace, case.expected)
                _QUALITY_CACHE[judge_cache_key] = quality
            except Exception as exc:
                text_error = str(exc).casefold()
                judge_status = (
                    "blocked"
                    if any(value in text_error for value in ("unavailable", "timeout", "timed out"))
                    else "unverified"
                )
                issues.append(f"semantic judge unavailable or invalid: {exc}")
    status = quality_gate(
        quality,
        calibration_ok=calibration_ok if judge_present else None,
        hard_passed=hard_passed,
    )
    if work_blocked:
        status = "blocked"
    if not judge_present:
        status = (
            "passed"
            if mode == "mock" and hard_passed
            else "unverified"
            if hard_passed
            else "failed"
        )
    elif judge_status is not None and quality is None and hard_passed:
        status = judge_status
    return TravelerReport(
        case_id=case.case_id,
        title=case.title,
        passed=status == "passed",
        observations=tuple(observations),
        final_state=final_state,
        issues=tuple(issues),
        status=status,
        hard_checks=tuple(checks),
        quality=quality,
        judge_cache_key=judge_cache_key,
        candidate_version=candidate_version,
        policy_version=policy_version,
        execution_mode=mode,
        judge_present=judge_present,
        suite_id=_suite_id(case),
        case_hash=case_hash(case),
        source_session_id=str(session_id),
    )


async def replay_traveler_cases(
    runtime: Any,
    cases: Sequence[TravelerCase] | None = None,
    *,
    mode: ExecutionMode = "mock",
    judge_provider: Any | None = None,
    calibration_ok: bool | None = None,
    candidate_version: str = "working-tree",
    policy_version: str = "traveler-policy-v1",
) -> tuple[TravelerReport, ...]:
    """Replay cases with execution mode independent from optional semantic judging."""

    if mode not in {"mock", "live"}:
        raise ValueError("mode must be mock or live")
    selected = load_traveler_cases() if cases is None else tuple(cases)
    return tuple(
        [
            await replay_traveler_case(
                runtime,
                case,
                mode=mode,
                judge_provider=judge_provider,
                calibration_ok=calibration_ok,
                candidate_version=candidate_version,
                policy_version=policy_version,
            )
            for case in selected
        ]
    )


__all__ = [
    "ExecutionMode",
    "TravelerCase",
    "TravelerReport",
    "TurnObservation",
    "case_hash",
    "load_traveler_cases",
    "replay_traveler_case",
    "replay_traveler_cases",
    "safe_trace",
    "validate_traveler_case",
]
