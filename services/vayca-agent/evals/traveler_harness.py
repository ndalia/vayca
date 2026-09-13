"""Replay durable traveler conversations against the real private intake path."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from hashlib import sha256
from pathlib import Path
from typing import Any
from uuid import UUID

from vayca_agent.services.conversation_state import state_diff as _state_diff

_GOLDEN_PATH = Path(__file__).with_name("traveler_golden.json")
_QUALITY_CACHE: dict[str, dict[str, Any]] = {}


@dataclass(frozen=True, slots=True)
class TravelerCase:
    case_id: str
    title: str
    tags: tuple[str, ...]
    turns: tuple[dict[str, Any], ...]
    expected: dict[str, Any]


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
    provider_calls: int
    delivery_count: int
    latency_ms: int
    cost: str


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

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def load_traveler_cases(path: Path = _GOLDEN_PATH) -> tuple[TravelerCase, ...]:
    values = json.loads(path.read_text())
    if not isinstance(values, list):
        raise ValueError("traveler golden set must be a list")
    cases = []
    for value in values:
        if not isinstance(value, dict):
            continue
        turns = tuple(turn for turn in value.get("turns", []) if isinstance(turn, dict))
        cases.append(
            TravelerCase(
                case_id=str(value["case_id"]),
                title=str(value["title"]),
                tags=tuple(str(tag) for tag in value.get("tags", [])),
                turns=turns,
                expected=dict(value.get("expected", {})),
            )
        )
    return tuple(cases)


def _state_issues(expected: dict[str, Any], observed: dict[str, Any], prefix: str) -> list[str]:
    return [
        f"{prefix} state {key!r}: expected {value!r}, observed {observed.get(key)!r}"
        for key, value in expected.items()
        if observed.get(key) != value
    ]


def _turn_issues(turn: dict[str, Any], observation: dict[str, Any], index: int) -> list[str]:
    expected = turn.get("expect", {})
    if not isinstance(expected, dict):
        return []
    prefix = f"turn {index}: {turn.get('text', '')!r}"
    reply = str(observation.get("reply") or "")
    issues = []
    fragments = expected.get("response_contains", [])
    if isinstance(fragments, str):
        fragments = [fragments]
    for fragment in fragments if isinstance(fragments, list) else []:
        if str(fragment).casefold() not in reply.casefold():
            issues.append(f"{prefix} response missing {fragment!r}: {reply!r}")
    if "reply_count" in expected and observation["reply_count"] != expected["reply_count"]:
        issues.append(
            f"{prefix} reply count: expected {expected['reply_count']!r}, "
            f"observed {observation['reply_count']!r}"
        )
    if (
        "pending_question" in expected
        and observation["state"].get("pending_question") != expected["pending_question"]
    ):
        issues.append(
            f"{prefix} pending question: expected {expected['pending_question']!r}, "
            f"observed {observation['state'].get('pending_question')!r}"
        )
    issues.extend(_state_issues(expected.get("state", {}), observation["state"], prefix))
    if observation.get("process_status") != "completed":
        issues.append(f"{prefix} work did not complete: {observation.get('process_status')!r}")
    return issues


async def replay_traveler_case(
    runtime: Any,
    case: TravelerCase,
    *,
    mode: str = "mock",
    judge_provider: Any | None = None,
    calibration_ok: bool | None = None,
    candidate_version: str = "working-tree",
    policy_version: str = "traveler-policy-v1",
):
    """Run one golden conversation and retain enough evidence to diagnose a failure."""

    from vayca_agent.services.agent_lab import LAB_TENANT_ID, AgentLab
    from vayca_agent.services.inbox import process

    lab = AgentLab(runtime)
    session = await lab.create_session(mode)
    session_id = UUID(session["session_id"])
    observations: list[dict[str, Any]] = []
    assistant_count = 0
    issues: list[str] = []

    for index, turn in enumerate(case.turns, 1):
        text = str(turn.get("text") or "")
        before = await lab.view(session_id)
        queued = await lab.send_message(
            session_id,
            text,
            external_message_id=(
                str(turn["external_message_id"])
                if turn.get("external_message_id") is not None
                else None
            ),
        )
        process_status = await process(runtime, LAB_TENANT_ID, UUID(queued["work_id"]))
        view = await lab.view(session_id)
        assistants = [item for item in view["transcript"] if item["role"] == "assistant"]
        new_assistants = assistants[assistant_count:]
        assistant_count = len(assistants)
        last_run = view["runs"][-1] if view["runs"] else None
        observation = {
            "turn": index,
            "text": text,
            "work_id": queued["work_id"],
            "process_status": process_status,
            "reply": new_assistants[-1]["text"] if new_assistants else None,
            "reply_count": len(new_assistants),
            "question_keys": [item["question_key"] for item in new_assistants],
            "before_state": before["final_state"],
            "state": view["final_state"],
            "run": last_run,
            "route_decision": (last_run or {}).get("routing_decision", {}),
            "pending_flow": view["final_state"].get("pending_flow"),
            "state_diff": _state_diff(before["final_state"], view["final_state"]),
            "tool_calls": [],
            "provider_calls": int((last_run or {}).get("model_calls", 0)),
            "delivery_count": len(new_assistants),
            "latency_ms": int((last_run or {}).get("latency_ms", 0)),
            "cost": str((last_run or {}).get("estimated_cost", "0")),
        }
        observations.append(observation)
        issues.extend(_turn_issues(turn, observation, index))

    final_view = await lab.view(session_id)
    final_state = final_view["final_state"]
    issues.extend(_state_issues(case.expected.get("final_state", {}), final_state, "final"))
    question_keys = [
        item["question_key"]
        for item in final_view["transcript"]
        if item["role"] == "assistant" and item.get("question_key")
    ]
    if case.expected.get("no_repeated_questions") and len(question_keys) != len(set(question_keys)):
        issues.append(f"repeated question keys: {question_keys!r}")
    if mode == "mock":
        model_calls = sum(int(run["model_calls"]) for run in final_view["runs"])
        if model_calls:
            issues.append(f"mock replay made {model_calls} model calls")

    from .traveler_quality import hard_checks, judge_quality, quality_gate

    checks = hard_checks(case, observations, final_state, mode=mode)
    issues.extend(check["message"] for check in checks if not check["passed"])
    hard_passed = not any(not check["passed"] for check in checks) and not issues
    quality = None
    judge_cache_key = None
    judge_status = None
    if mode == "ollama" and judge_provider is not None:
        payload = {
            "case_id": case.case_id,
            "observations": observations,
            "final_state": final_state,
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
                quality = await judge_quality(
                    judge_provider,
                    {"observations": observations, "final_state": final_state},
                    case.expected,
                )
                _QUALITY_CACHE[judge_cache_key] = quality
            except Exception as exc:
                judge_status = "blocked" if "unavailable" in str(exc).casefold() else "unverified"
                issues.append(f"semantic judge unavailable: {exc}")
    status = quality_gate(
        quality,
        calibration_ok=calibration_ok if mode == "ollama" else True,
        hard_passed=hard_passed,
    )
    if mode == "mock":
        status = "passed" if hard_passed else "failed"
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
    )


async def replay_traveler_cases(
    runtime: Any,
    cases=None,
    *,
    mode: str = "mock",
    judge_provider: Any | None = None,
    calibration_ok: bool | None = None,
):
    cases = tuple(cases or load_traveler_cases())
    return tuple(
        await replay_traveler_case(
            runtime,
            case,
            mode=mode,
            judge_provider=judge_provider,
            calibration_ok=calibration_ok,
        )
        for case in cases
    )
