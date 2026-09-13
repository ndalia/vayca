"""Replay durable traveler conversations against the real private intake path."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any
from uuid import UUID

_GOLDEN_PATH = Path(__file__).with_name("traveler_golden.json")


@dataclass(frozen=True, slots=True)
class TravelerCase:
    case_id: str
    title: str
    tags: tuple[str, ...]
    turns: tuple[dict[str, Any], ...]
    expected: dict[str, Any]


@dataclass(frozen=True, slots=True)
class TravelerReport:
    case_id: str
    title: str
    passed: bool
    observations: tuple[dict[str, Any], ...]
    final_state: dict[str, Any]
    issues: tuple[str, ...] = ()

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


async def replay_traveler_case(runtime: Any, case: TravelerCase, *, mode: str = "mock"):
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

    return TravelerReport(
        case_id=case.case_id,
        title=case.title,
        passed=not issues,
        observations=tuple(observations),
        final_state=final_state,
        issues=tuple(issues),
    )


async def replay_traveler_cases(runtime: Any, cases=None, *, mode: str = "mock"):
    cases = tuple(cases or load_traveler_cases())
    return tuple(await replay_traveler_case(runtime, case, mode=mode) for case in cases)
