"""Layered traveler evaluation: hard invariants first, local language judging second."""

from __future__ import annotations

import json
import random
import re
from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from vayca_agent.services.modeling import (
    ModelRequest,
    ModelResponse,
    ModelRouter,
    ModelTask,
    ModelTier,
    OllamaProvider,
)

QUALITY_DIMENSIONS = (
    "groundedness",
    "context_continuity",
    "clarity",
    "preference_fit",
    "actionability",
    "uncertainty_honesty",
)

TRAVELER_EXPECTED_FIELDS = frozenset(
    {
        "final_state",
        "no_repeated_questions",
        "no_schedule_overlap",
        "meal_slots_exact_once",
        "min_anchors_per_day",
        "no_day_trips_without_opt_in",
        "required_tools",
        "no_tool_failures",
        "required_question_keys",
        "expected_reply_fragments",
    }
)
TRAVELER_TURN_EXPECTED_FIELDS = frozenset(
    {"response_contains", "reply_count", "pending_question", "state", "required_tools"}
)
TRAVELER_TURN_FIELDS = frozenset({"text", "external_message_id", "expect"})


class QualityScores(BaseModel):
    model_config = ConfigDict(extra="forbid")

    groundedness: int = Field(ge=1, le=5)
    context_continuity: int = Field(ge=1, le=5)
    clarity: int = Field(ge=1, le=5)
    preference_fit: int = Field(ge=1, le=5)
    actionability: int = Field(ge=1, le=5)
    uncertainty_honesty: int = Field(ge=1, le=5)

    @property
    def mean(self) -> float:
        values = self.model_dump().values()
        return round(sum(values) / len(values), 3)


class EvidenceSpan(BaseModel):
    model_config = ConfigDict(extra="forbid")

    quote: str = Field(min_length=1, max_length=300)
    reason: str = Field(min_length=1, max_length=300)


class QualityJudgeResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    scores: QualityScores
    failure_category: str = Field(default="none", max_length=80)
    findings: list[str] = Field(default_factory=list, max_length=10)
    evidence_spans: list[EvidenceSpan] = Field(default_factory=list, min_length=1, max_length=12)
    overall_summary: str = Field(default="", max_length=500)


class PairwiseResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # A/B are the blinded wire labels. The baseline/candidate aliases keep
    # compatibility with older local judge fixtures and are mapped below.
    winner: Literal["A", "B", "baseline", "candidate", "tie"]
    rationale: str = Field(min_length=1, max_length=500)
    evidence_spans: list[EvidenceSpan] = Field(default_factory=list, min_length=1, max_length=12)


class JudgeUnavailable(RuntimeError):
    """The configured semantic judge could not produce a validated result."""


JUDGE_PROMPT = """You are a blinded evaluator for a travel assistant.
Score only the assistant's observable responses against the supplied trace and expected
behavior. Do not reward invented venues, bookings, dates, or certainty. A hard invariant
failure is supplied separately and cannot be excused by fluent language. Use 1-5 for each
dimension, include short evidence quotes copied exactly from the supplied trace, and return
only JSON.
"""

_EMAIL_RE = re.compile(r"\b[A-Z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Z0-9-]+(?:\.[A-Z0-9-]+)+\b", re.I)
_DATA_URI_RE = re.compile(r"\bdata:[^;\s]+;base64,[A-Z0-9+/=]+", re.I)
_BEARER_RE = re.compile(r"\bBearer\s+[A-Z0-9._~+/=-]+", re.I)
_JWT_RE = re.compile(r"\beyJ[A-Z0-9_-]+\.[A-Z0-9_-]+\.[A-Z0-9_-]+\b", re.I)
_ASSIGNED_SECRET_RE = re.compile(
    r"\b(?:api[-_ ]?key|access[-_ ]?token|refresh[-_ ]?token|authorization|password|secret|token)"
    r"\s*[:=]\s*[^\s,;]+",
    re.I,
)
_QUERY_SECRET_RE = re.compile(
    r"([?&](?:api[-_ ]?key|access[-_ ]?token|refresh[-_ ]?token|signature|secret|token)=)"
    r"[^&#\s]+",
    re.I,
)
_KNOWN_TOKEN_RE = re.compile(
    r"\b(?:sk-[A-Z0-9]{8,}|gh[pousr]_[A-Z0-9_]{8,}|xox[baprs]-[A-Z0-9-]{8,}|AIza[A-Z0-9_-]{20,})\b",
    re.I,
)
_SENSITIVE_KEY_RE = re.compile(
    r"(?:^|_)(?:api_key|access_token|refresh_token|id_token|token|secret|password|"
    r"authorization|cookie|set_cookie|credential|private_key|signature|webhook_secret|"
    r"email|phone|address|latitude|longitude|raw_media|media|attachment|attachments|"
    r"image|photo|audio|video|blob|bytes|storage_key|external_id)(?:$|_)",
)
_MEDIA_KEY_RE = re.compile(
    r"(?:^|_)(?:raw_media|media|attachment|attachments|image|photo|audio|video|blob|bytes)(?:$|_)"
)
_VERSION_KEYS = frozenset(
    {
        "version",
        "versions",
        "candidate_version",
        "baseline_version",
        "prompt_version",
        "policy_version",
        "router_version",
        "eval_version",
        "dataset_version",
        "commit",
        "commit_sha",
        "git_sha",
        "revision",
        "branch",
        "release",
    }
)
_PAIRWISE_IDENTITY_KEYS = frozenset(
    {"provider", "model", "initial_model", "final_model", "initial_tier", "final_tier"}
)
_PAIRWISE_EVAL_KEYS = frozenset(
    {
        "quality",
        "hard_checks",
        "status",
        "passed",
        "hard_passed",
        "issues",
        "pairwise",
        "judge_cache_key",
        "evidence_verified",
        "mean_score",
        "scores",
        "failure_category",
        "findings",
        "overall_summary",
    }
)


def _normalized_key(key: Any) -> str:
    text = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", str(key))
    return re.sub(r"[^a-z0-9]+", "_", text.casefold()).strip("_")


def _is_sensitive_key(key: Any) -> bool:
    return bool(_SENSITIVE_KEY_RE.search(_normalized_key(key)))


def _is_media_key(key: Any) -> bool:
    return bool(_MEDIA_KEY_RE.search(_normalized_key(key)))


def _sanitize_text(value: str) -> str:
    value = _DATA_URI_RE.sub("[REDACTED_MEDIA]", value)
    value = _BEARER_RE.sub("[REDACTED_SECRET]", value)
    value = _JWT_RE.sub("[REDACTED_SECRET]", value)
    value = _ASSIGNED_SECRET_RE.sub("[REDACTED_SECRET]", value)
    value = _QUERY_SECRET_RE.sub(r"\1[REDACTED_SECRET]", value)
    value = _KNOWN_TOKEN_RE.sub("[REDACTED_SECRET]", value)
    return _EMAIL_RE.sub("[REDACTED_EMAIL]", value)


def sanitize_trace(value: Any, *, _key: Any = "") -> Any:
    """Return a JSON-like trace with sensitive fields and inline secrets removed.

    Every trace is sanitized, including Lab records marked synthetic; provenance flags
    describe origin, not the contents of user-entered text.
    """

    if _is_media_key(_key):
        return "[REDACTED_MEDIA]"
    if _is_sensitive_key(_key):
        return "[REDACTED_SENSITIVE]"
    if isinstance(value, Mapping):
        return {str(key): sanitize_trace(item, _key=key) for key, item in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [sanitize_trace(item, _key=_key) for item in value]
    if isinstance(value, (bytes, bytearray, memoryview)):
        return "[REDACTED_MEDIA]"
    if isinstance(value, str):
        return _sanitize_text(value)
    return value


def safe_trace(value: Any) -> Any:
    """Public export-safe trace helper used by Lab regression/case export."""

    return sanitize_trace(value)


def _is_version_key(key: Any) -> bool:
    normalized = _normalized_key(key)
    return (
        normalized in _VERSION_KEYS
        or normalized.endswith("_version")
        or normalized.startswith("version_")
        or normalized.endswith("_commit")
        or normalized.endswith("_sha")
    )


def strip_version_metadata(value: Any) -> Any:
    """Remove release/version and evaluation-derived fields before pairwise judging."""

    if isinstance(value, Mapping):
        return {
            str(key): strip_version_metadata(item)
            for key, item in value.items()
            if not _is_version_key(key)
            and _normalized_key(key) not in _PAIRWISE_IDENTITY_KEYS
            and _normalized_key(key) not in _PAIRWISE_EVAL_KEYS
        }
    if isinstance(value, (list, tuple, set)):
        return [strip_version_metadata(item) for item in value]
    return value


def _pairwise_trace(value: Mapping[str, Any]) -> dict[str, Any]:
    """Keep observed trace/state from reports, excluding evaluator projections."""

    sanitized = sanitize_trace(value)
    if not isinstance(sanitized, Mapping):
        return {}
    observed = {}
    for key in ("observations", "final_state"):
        if key in sanitized:
            observed[key] = sanitized[key]
    if observed:
        return strip_version_metadata(observed)
    return strip_version_metadata(sanitized)


def _trace_strings(value: Any) -> list[str]:
    if isinstance(value, Mapping):
        result: list[str] = []
        for item in value.values():
            result.extend(_trace_strings(item))
        return result
    if isinstance(value, (list, tuple, set)):
        result: list[str] = []
        for item in value:
            result.extend(_trace_strings(item))
        return result
    return [value] if isinstance(value, str) else []


def _evidence_span_errors(spans: Sequence[Any], trace: Mapping[str, Any]) -> list[str]:
    corpus = _trace_strings(sanitize_trace(trace))
    errors = []
    for index, span in enumerate(spans):
        quote = (
            span.quote
            if isinstance(span, EvidenceSpan)
            else span.get("quote")
            if isinstance(span, Mapping)
            else None
        )
        if not isinstance(quote, str) or not quote or not any(quote in text for text in corpus):
            errors.append(f"evidence span {index} is not an exact quote from the sanitized trace")
    return errors


def verify_evidence_spans(spans: Sequence[Any], trace: Mapping[str, Any]) -> bool:
    """Return whether every evidence quote occurs verbatim in the sanitized trace."""

    return bool(spans) and not _evidence_span_errors(spans, trace)


def _trace_payload(trace: Mapping[str, Any], expected: Mapping[str, Any]) -> str:
    return json.dumps(
        {"trace": sanitize_trace(trace), "expected": sanitize_trace(expected)},
        default=str,
        ensure_ascii=False,
        sort_keys=True,
    )


def _mapping_value(observed: Any, key: Any, expected: Any) -> bool:
    return isinstance(observed, Mapping) and key in observed and observed[key] == expected


def _valid_string_list(value: Any) -> bool:
    return isinstance(value, (list, tuple)) and all(
        isinstance(item, str) and item for item in value
    )


def _validate_contract(case: Any, add) -> Mapping[str, Any]:
    expected = getattr(case, "expected", {})
    if not isinstance(expected, Mapping):
        add("expected.mapping", False, "case expected value must be an object")
        return {}
    unsupported = sorted(set(expected) - TRAVELER_EXPECTED_FIELDS)
    if unsupported:
        add(
            "unsupported_expected_fields",
            False,
            "case contains unsupported expected fields",
            {"fields": unsupported},
        )
    if "final_state" in expected and not isinstance(expected["final_state"], Mapping):
        add("expected.final_state.mapping", False, "expected final_state must be an object")
    for key in ("required_question_keys", "expected_reply_fragments"):
        if key in expected and not _valid_string_list(expected[key]):
            add(f"{key}.type", False, f"{key} must be a list of strings")
    turns = getattr(case, "turns", ())
    if not isinstance(turns, Sequence) or isinstance(turns, (str, bytes)):
        add("turns.sequence", False, "case turns must be a list")
        return expected
    for index, turn in enumerate(turns, 1):
        if not isinstance(turn, Mapping):
            add(f"turn.{index}.mapping", False, "turn must be an object")
            continue
        unsupported_turn = sorted(set(turn) - TRAVELER_TURN_FIELDS)
        if unsupported_turn:
            add(
                f"turn.{index}.unsupported_fields",
                False,
                "turn contains unsupported fields",
                {"fields": unsupported_turn},
            )
        if not isinstance(turn.get("text"), str) or not turn.get("text", "").strip():
            add(f"turn.{index}.text", False, "turn text is missing")
        turn_expected = turn.get("expect", {})
        if not isinstance(turn_expected, Mapping):
            add(f"turn.{index}.expect.mapping", False, "turn expect value must be an object")
            continue
        unsupported_expected = sorted(set(turn_expected) - TRAVELER_TURN_EXPECTED_FIELDS)
        if unsupported_expected:
            add(
                f"turn.{index}.unsupported_expected_fields",
                False,
                "turn contains unsupported expected fields",
                {"fields": unsupported_expected},
            )
        fragments = turn_expected.get("response_contains")
        if fragments is not None and not isinstance(fragments, (str, list, tuple)):
            add(
                f"turn.{index}.response_contains", False, "response_contains must be text or a list"
            )
        if isinstance(fragments, (list, tuple)) and any(
            not isinstance(item, str) for item in fragments
        ):
            add(
                f"turn.{index}.response_contains.items",
                False,
                "response_contains items must be text",
            )
        if "reply_count" in turn_expected and (
            type(turn_expected["reply_count"]) is not int or turn_expected["reply_count"] < 0
        ):
            add(f"turn.{index}.reply_count", False, "reply_count must be a non-negative integer")
        if "state" in turn_expected and not isinstance(turn_expected["state"], Mapping):
            add(f"turn.{index}.state.mapping", False, "turn state must be an object")
        if "required_tools" in turn_expected and not _valid_string_list(
            turn_expected["required_tools"]
        ):
            add(f"turn.{index}.required_tools", False, "required_tools must be a list of strings")
    return expected


def _tool_names(value: Any) -> set[str]:
    if not isinstance(value, list):
        return set()
    names = set()
    for call in value:
        if isinstance(call, Mapping):
            name = call.get("name") or call.get("tool") or call.get("tool_name") or call.get("type")
            if name:
                names.add(str(name))
        elif call:
            names.add(str(call))
    return names


def _tool_failures(value: Any) -> list[Any]:
    if not isinstance(value, list):
        return []
    failures = []
    for call in value:
        if not isinstance(call, Mapping):
            continue
        outcome = str(call.get("outcome_type") or call.get("outcome") or "").casefold()
        output = call.get("output_state")
        if (
            "fail" in outcome
            or "error" in outcome
            or (isinstance(output, Mapping) and output.get("error"))
        ):
            failures.append(call)
    return failures


def hard_checks(
    case: Any,
    observations: Sequence[Mapping[str, Any]],
    final_state: Mapping[str, Any],
    *,
    mode: str,
) -> list[dict[str, Any]]:
    """Return authoritative checks; semantic judging cannot override these."""

    if mode not in {"mock", "live"}:
        raise ValueError("mode must be mock or live")

    checks: list[dict[str, Any]] = []

    def add(
        rule_id: str,
        passed: bool,
        message: str,
        evidence: Mapping[str, Any] | None = None,
    ) -> None:
        checks.append(
            {
                "rule_id": rule_id,
                "passed": type(passed) is bool and passed,
                "category": "constraint_failure" if not passed else "",
                "message": message,
                "evidence": dict(evidence or {}),
            }
        )

    if mode == "mock":
        calls = 0
        missing_call_counts = False
        for observation in observations:
            if not isinstance(observation, Mapping):
                missing_call_counts = True
                continue
            count = observation.get("provider_calls")
            if type(count) is int:
                calls += count
            else:
                missing_call_counts = True
        add(
            "mock_zero_model_calls",
            not missing_call_counts and calls == 0,
            "mock mode made no model calls",
            {"calls": calls, "missing_call_counts": missing_call_counts},
        )

    expected = _validate_contract(case, add)
    expected_final = expected.get("final_state", {})
    if isinstance(expected_final, Mapping):
        for key, value in expected_final.items():
            passed = _mapping_value(final_state, key, value)
            add(
                f"final_state.{key}",
                passed,
                f"final state {key} matches"
                if passed
                else f"final state {key} differs or is missing",
                {
                    "expected": value,
                    "observed": final_state.get(key) if isinstance(final_state, Mapping) else None,
                },
            )

    if expected.get("no_repeated_questions") is not None:
        if type(expected["no_repeated_questions"]) is not bool:
            add("no_repeated_questions.type", False, "no_repeated_questions must be boolean")
        else:
            keys = [
                key
                for observation in observations
                if isinstance(observation, Mapping)
                for key in observation.get("question_keys", [])
                if key
            ]
            repeated = sorted({key for key in keys if keys.count(key) > 1})
            add(
                "no_repeated_questions",
                not repeated if expected["no_repeated_questions"] else True,
                "question keys are unique" if not repeated else "question keys are repeated",
                {"repeated": repeated},
            )

    observed_question_keys = {
        str(key)
        for observation in observations
        if isinstance(observation, Mapping)
        for key in observation.get("question_keys", [])
        if key
    }
    required_question_keys = expected.get("required_question_keys")
    if required_question_keys is not None and _valid_string_list(required_question_keys):
        missing = [key for key in required_question_keys if key not in observed_question_keys]
        add(
            "required_question_keys",
            not missing,
            "required question keys were observed"
            if not missing
            else "required question keys are missing",
            {"missing": missing, "observed": sorted(observed_question_keys)},
        )

    expected_reply_fragments = expected.get("expected_reply_fragments")
    if expected_reply_fragments is not None and _valid_string_list(expected_reply_fragments):
        replies = [
            observation.get("reply")
            for observation in observations
            if isinstance(observation, Mapping) and isinstance(observation.get("reply"), str)
        ]
        corpus = "\n".join(replies).casefold()
        missing = [
            fragment for fragment in expected_reply_fragments if fragment.casefold() not in corpus
        ]
        add(
            "expected_reply_fragments",
            not missing,
            "expected reply fragments were observed"
            if not missing
            else "expected reply fragments are missing",
            {"missing": missing},
        )

    required_tools = expected.get("required_tools")
    if required_tools is not None:
        if not _valid_string_list(required_tools):
            add("required_tools.type", False, "required_tools must be a list of strings")
        else:
            observed_tools = {
                name
                for observation in observations
                if isinstance(observation, Mapping)
                for name in _tool_names(observation.get("tool_calls"))
            }
            missing = [name for name in required_tools if name not in observed_tools]
            add(
                "required_tools",
                not missing,
                "required tools were observed"
                if not missing
                else "required tool observations are missing",
                {"missing": missing, "observed": sorted(observed_tools)},
            )
    if expected.get("no_tool_failures") is not None:
        if type(expected["no_tool_failures"]) is not bool:
            add("no_tool_failures.type", False, "no_tool_failures must be boolean")
        elif expected["no_tool_failures"]:
            failures = [
                failure
                for observation in observations
                if isinstance(observation, Mapping)
                for failure in _tool_failures(observation.get("tool_calls"))
            ]
            add(
                "no_tool_failures",
                not failures,
                "tool observations have no failures"
                if not failures
                else "a tool observation failed",
                {"failures": failures},
            )

    for index, turn in enumerate(getattr(case, "turns", ()), 1):
        if index > len(observations):
            add(f"turn.{index}.observed", False, "turn was not observed")
            continue
        observation = observations[index - 1]
        if not isinstance(observation, Mapping):
            add(f"turn.{index}.observed", False, "turn observation is not an object")
            continue
        expected_turn = turn.get("expect", {}) if isinstance(turn, Mapping) else {}
        if not isinstance(expected_turn, Mapping):
            continue
        route_decision = observation.get("route_decision")
        route = route_decision.get("route") if isinstance(route_decision, Mapping) else None
        if isinstance(turn, Mapping) and re_match_new_trip(str(turn.get("text") or "")):
            add(
                f"turn.{index}.new_trip_precedence",
                route == "new_trip",
                "explicit new-trip request supersedes stale flows",
                {"route": route},
            )
        if route in {
            "new_trip",
            "trip_creation_answer",
            "planning",
            "planning_or_clarify",
            "pending_answer_candidate",
            "existing_trip_action",
            "trip_selection",
        }:
            handler = route_decision.get("handler") if isinstance(route_decision, Mapping) else None
            add(
                f"turn.{index}.handler_observed",
                isinstance(handler, str) and bool(handler.strip()),
                "dispatch handler is recorded" if handler else "dispatch handler is missing",
                {"route": route, "handler": handler},
            )
        process_status = observation.get("process_status")
        add(
            f"turn.{index}.process_completed",
            process_status == "completed",
            "turn work completed"
            if process_status == "completed"
            else "turn work is missing or incomplete",
            {"observed": process_status},
        )
        if "run" not in observation or observation.get("run") is None:
            replayed = observation.get("idempotent_replay") is True and isinstance(
                observation.get("duplicate_of_run_id"), str
            )
            add(
                f"turn.{index}.run_observed",
                replayed,
                "idempotent replay references the prior observed run"
                if replayed
                else "turn run trace is missing",
                {
                    "idempotent_replay": replayed,
                    "duplicate_of_run_id": observation.get("duplicate_of_run_id"),
                },
            )
        if "response_contains" in expected_turn:
            fragments = expected_turn["response_contains"]
            fragments = [fragments] if isinstance(fragments, str) else fragments
            reply = observation.get("reply")
            missing = (
                [
                    str(fragment)
                    for fragment in fragments
                    if isinstance(reply, str) and str(fragment).casefold() not in reply.casefold()
                ]
                if isinstance(fragments, (list, tuple))
                else ["invalid response_contains"]
            )
            if not isinstance(reply, str):
                missing = (
                    [str(fragment) for fragment in fragments]
                    if isinstance(fragments, (list, tuple))
                    else [str(fragments)]
                )
            add(
                f"turn.{index}.response_contains",
                not missing,
                "response contains expected text"
                if not missing
                else "response text is missing or incomplete",
                {"missing": missing, "reply": reply},
            )
        if "reply_count" in expected_turn:
            observed_count = observation.get("reply_count")
            add(
                f"turn.{index}.reply_count",
                type(observed_count) is int and observed_count == expected_turn["reply_count"],
                "reply count matches"
                if observed_count == expected_turn["reply_count"]
                else "reply count differs or is missing",
                {"expected": expected_turn["reply_count"], "observed": observed_count},
            )
        if "pending_question" in expected_turn:
            state = observation.get("state")
            observed = state.get("pending_question") if isinstance(state, Mapping) else None
            add(
                f"turn.{index}.pending_question",
                _mapping_value(state, "pending_question", expected_turn["pending_question"]),
                "pending question matches"
                if observed == expected_turn["pending_question"]
                else "pending question differs or is missing",
                {"expected": expected_turn["pending_question"], "observed": observed},
            )
        if isinstance(expected_turn.get("state"), Mapping):
            state = observation.get("state")
            for key, value in expected_turn["state"].items():
                passed = _mapping_value(state, key, value)
                add(
                    f"turn.{index}.state.{key}",
                    passed,
                    f"turn state {key} matches"
                    if passed
                    else f"turn state {key} differs or is missing",
                    {
                        "expected": value,
                        "observed": state.get(key) if isinstance(state, Mapping) else None,
                    },
                )
        if "required_tools" in expected_turn and _valid_string_list(
            expected_turn["required_tools"]
        ):
            observed_tools = _tool_names(observation.get("tool_calls"))
            missing = [
                name for name in expected_turn["required_tools"] if name not in observed_tools
            ]
            add(
                f"turn.{index}.required_tools",
                not missing,
                "turn required tools were observed"
                if not missing
                else "turn required tool observations are missing",
                {"missing": missing, "observed": sorted(observed_tools)},
            )

    itinerary = final_state.get("itinerary") if isinstance(final_state, Mapping) else None
    itinerary_rules = {
        "no_schedule_overlap",
        "meal_slots_exact_once",
        "min_anchors_per_day",
        "no_day_trips_without_opt_in",
    }
    itinerary_requested = any(key in expected for key in itinerary_rules)
    if itinerary_requested and not isinstance(itinerary, Mapping):
        add("itinerary.present", False, "itinerary is missing for an itinerary check")
    days = itinerary.get("days") if isinstance(itinerary, Mapping) else None
    if itinerary_requested and not isinstance(days, list):
        add("itinerary.days", False, "itinerary days are missing for an itinerary check")
        days = []
    if itinerary_requested and not days:
        add("itinerary.days.non_empty", False, "itinerary has no days to check")
    for day in days or []:
        if not isinstance(day, Mapping):
            add("itinerary.day.mapping", False, "itinerary day is not an object")
            continue
        date = day.get("date")
        schedule = day.get("schedule")
        if not isinstance(schedule, list):
            if expected.get("no_schedule_overlap") or expected.get("meal_slots_exact_once"):
                add(f"schedule.{date}.list", False, f"{date} schedule is missing")
            schedule = []
        if expected.get("no_schedule_overlap"):
            intervals = []
            invalid_items = []
            for item in schedule:
                if not isinstance(item, Mapping):
                    invalid_items.append(item)
                    continue
                try:
                    start = datetime.fromisoformat(str(item["starts_local"]))
                    end = datetime.fromisoformat(str(item["ends_local"]))
                except (KeyError, TypeError, ValueError):
                    invalid_items.append(item)
                    continue
                if (start.tzinfo is None) != (end.tzinfo is None) or (
                    intervals and (start.tzinfo is None) != (intervals[0][0].tzinfo is None)
                ):
                    invalid_items.append(item)
                    continue
                if end <= start:
                    invalid_items.append(item)
                    continue
                intervals.append((start, end, item))
            add(
                f"no_schedule_overlap.{date}.items_valid",
                not invalid_items,
                f"{date} scheduled items have valid intervals"
                if not invalid_items
                else f"{date} has incomplete scheduled intervals",
                {"invalid": invalid_items},
            )
            intervals.sort(key=lambda value: value[0])
            overlaps = [
                {
                    "left": left.get("title") or left.get("option_index"),
                    "right": right.get("title") or right.get("option_index"),
                }
                for (_, left_end, left), (right_start, _, right) in zip(
                    intervals, intervals[1:], strict=False
                )
                if right_start < left_end
            ]
            add(
                f"no_schedule_overlap.{date}",
                not overlaps,
                f"{date} has no overlapping scheduled items",
                {"overlaps": overlaps},
            )
        if expected.get("meal_slots_exact_once"):
            requested = day.get("requested_meal_slots")
            if requested is None and isinstance(itinerary, Mapping):
                requested = itinerary.get("meal_slots")
            if not _valid_string_list(requested):
                add(f"meal.{date}.requested_slots", False, f"{date} meal slots are missing")
                requested = []
            sourced = [
                str(item.get("meal"))
                for item in schedule
                if isinstance(item, Mapping) and item.get("meal")
            ]
            open_windows = [
                str(item.get("meal"))
                for item in day.get("open_meal_windows", [])
                if isinstance(item, Mapping) and item.get("meal")
            ]
            for slot in sorted(set(requested) | set(sourced) | set(open_windows)):
                count = sourced.count(str(slot)) + open_windows.count(str(slot))
                add(
                    f"meal.{date}.{slot}",
                    count == (1 if slot in requested else 0),
                    f"{date} has one {slot} meal item or open window",
                    {"slot": slot, "count": count},
                )
        if expected.get("min_anchors_per_day") is not None:
            minimum = expected["min_anchors_per_day"]
            if type(minimum) is not int or minimum < 0:
                add(
                    f"anchors.{date}.minimum",
                    False,
                    "min_anchors_per_day must be a non-negative integer",
                )
            else:
                anchors = len(
                    {
                        item["option_index"]
                        for item in schedule
                        if isinstance(item, Mapping)
                        and not item.get("meal")
                        and type(item.get("option_index")) is int
                    }
                )
                add(
                    f"anchors.{date}",
                    anchors >= minimum and day.get("anchor_count") == anchors,
                    f"{date} has enough non-meal anchors",
                    {"minimum": minimum, "observed": anchors},
                )
        if expected.get("no_day_trips_without_opt_in"):
            day_trip = any(
                isinstance(item, Mapping) and bool(item.get("day_trip")) for item in schedule
            )
            preferences = final_state.get("preferences") if isinstance(final_state, Mapping) else {}
            preferences = preferences if isinstance(preferences, Mapping) else {}
            opted_in = preferences.get("day_trip_preference") == "include_day_trips"
            add(
                f"day_trip_opt_in.{date}",
                not day_trip or opted_in,
                "day trips require explicit opt-in",
                {"day_trip": day_trip, "opted_in": opted_in},
            )

    return checks


def re_match_new_trip(text: str) -> bool:
    lowered = text.casefold()
    return "new trip" in lowered or "another trip" in lowered or "separate trip" in lowered


async def judge_quality(
    provider: Any,
    trace: Mapping[str, Any],
    expected: Mapping[str, Any],
) -> dict[str, Any]:
    """Run one bounded structured judge call and fail closed on bad JSON/evidence."""

    if not isinstance(trace, Mapping) or not isinstance(expected, Mapping):
        raise JudgeUnavailable("judge trace and expected values must be objects")
    sanitized_trace = sanitize_trace(trace)
    sanitized_expected = sanitize_trace(expected)
    router = ModelRouter({ModelTier.FAST: provider})
    try:
        response: ModelResponse = await router.generate_structured(
            ModelRequest(
                messages=[
                    ("system", JUDGE_PROMPT),
                    ("human", _trace_payload(sanitized_trace, sanitized_expected)),
                ],
                task_type=ModelTask.CLASSIFICATION.value,
                response_schema=QualityJudgeResult,
                max_output_tokens=2048,
                reasoning_effort="low",
                latency_requirement_ms=30_000,
                metadata={"prompt_version": "traveler-judge-v1"},
            ),
            verify=lambda result: (
                isinstance(result.structured_output, QualityJudgeResult)
                and verify_evidence_spans(result.structured_output.evidence_spans, sanitized_trace)
            ),
        )
    except Exception as exc:
        attempts = getattr(exc, "attempts", ())
        provider_errors = ", ".join(
            str(getattr(attempt, "error", ""))
            for attempt in attempts
            if getattr(attempt, "error", None)
        )
        raise JudgeUnavailable(provider_errors or str(exc)) from exc
    result = response.structured_output
    if not isinstance(result, QualityJudgeResult):
        raise JudgeUnavailable("judge output did not validate")
    evidence_errors = _evidence_span_errors(result.evidence_spans, sanitized_trace)
    if evidence_errors:
        raise JudgeUnavailable("; ".join(evidence_errors))
    return {
        **result.model_dump(mode="json"),
        "mean_score": result.scores.mean,
        "evidence_verified": True,
        "provider": response.provider,
        "model": response.model,
        "latency_ms": response.latency_ms,
        "estimated_cost": str(response.estimated_cost),
    }


async def blind_pairwise(
    provider: Any,
    baseline: Mapping[str, Any],
    candidate: Mapping[str, Any],
    expected: Mapping[str, Any],
    *,
    seed: int,
) -> dict[str, Any]:
    """Compare two sanitized, version-blinded traces and map the result safely."""

    candidate_is_a = random.Random(seed).choice((True, False))
    a = _pairwise_trace(candidate if candidate_is_a else baseline)
    b = _pairwise_trace(baseline if candidate_is_a else candidate)
    sanitized_expected = strip_version_metadata(sanitize_trace(expected))
    prompt = {
        "A": a,
        "B": b,
        "expected": sanitized_expected,
        "instruction": "Choose A, B, or tie. The labels do not identify baseline or candidate.",
    }
    router = ModelRouter({ModelTier.FAST: provider})
    try:
        response = await router.generate_structured(
            ModelRequest(
                messages=[
                    ("system", JUDGE_PROMPT),
                    ("human", json.dumps(prompt, default=str, ensure_ascii=False, sort_keys=True)),
                ],
                task_type=ModelTask.CLASSIFICATION.value,
                response_schema=PairwiseResult,
                max_output_tokens=2048,
                reasoning_effort="low",
                latency_requirement_ms=30_000,
                metadata={"prompt_version": "traveler-pairwise-v1"},
            ),
            verify=lambda result: (
                isinstance(result.structured_output, PairwiseResult)
                and verify_evidence_spans(result.structured_output.evidence_spans, {"A": a, "B": b})
            ),
        )
    except Exception as exc:
        attempts = getattr(exc, "attempts", ())
        provider_errors = ", ".join(
            str(getattr(attempt, "error", ""))
            for attempt in attempts
            if getattr(attempt, "error", None)
        )
        raise JudgeUnavailable(provider_errors or str(exc)) from exc
    parsed = response.structured_output
    if not isinstance(parsed, PairwiseResult):
        raise JudgeUnavailable("pairwise output did not validate")
    winner = parsed.winner
    if winner in {"A", "B"}:
        candidate_won = (winner == "A") == candidate_is_a
        winner = "candidate" if candidate_won else "baseline"
    return {
        **parsed.model_dump(mode="json"),
        "winner": winner,
        "evidence_verified": True,
        "provider": response.provider,
        "model": response.model,
        "latency_ms": response.latency_ms,
        "estimated_cost": str(response.estimated_cost),
    }


def _quality_values(quality: Mapping[str, Any]) -> tuple[dict[str, Any], float] | None:
    scores = quality.get("scores")
    if not isinstance(scores, Mapping) or set(scores) != set(QUALITY_DIMENSIONS):
        return None
    if any(type(scores[key]) is not int or not 1 <= scores[key] <= 5 for key in QUALITY_DIMENSIONS):
        return None
    mean = quality.get("mean_score")
    computed = round(sum(scores.values()) / len(QUALITY_DIMENSIONS), 3)
    if (
        type(mean) not in {int, float}
        or isinstance(mean, bool)
        or round(float(mean), 3) != computed
    ):
        return None
    return dict(scores), computed


def quality_gate(
    quality: Mapping[str, Any] | None,
    *,
    calibration_ok: bool | None = None,
    hard_passed: bool = True,
) -> str:
    """Return promotion state; semantic judging never masks a hard failure."""

    if hard_passed is not True:
        return "failed"
    if quality is None:
        return "unverified"
    values = _quality_values(quality)
    if values is None or calibration_ok is not True:
        return "unverified"
    scores, mean = values
    return "passed" if mean >= 3.5 and min(scores.values()) >= 3 else "failed"


def build_ollama_provider(model: str, *, base_url: str, timeout: float = 30) -> OllamaProvider:
    return OllamaProvider(model, base_url=base_url, timeout=timeout)


__all__ = [
    "EvidenceSpan",
    "JudgeUnavailable",
    "PairwiseResult",
    "QualityJudgeResult",
    "QualityScores",
    "QUALITY_DIMENSIONS",
    "blind_pairwise",
    "build_ollama_provider",
    "hard_checks",
    "judge_quality",
    "quality_gate",
    "safe_trace",
    "sanitize_trace",
    "strip_version_metadata",
    "verify_evidence_spans",
]
