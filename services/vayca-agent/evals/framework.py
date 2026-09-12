"""Provider-neutral deterministic evaluation primitives for travel runs.

The evaluator consumes JSON-like projections from a VAYCA run.  It does not
call a model, a provider, or the database, so a production failure can be
replayed against a different prompt, router, or model without changing the
evaluation data format.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping
from dataclasses import asdict, dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Any


class FailureCategory(StrEnum):
    WRONG_TOOL = "wrong_tool"
    MISSING_TOOL = "missing_tool"
    TOOL_FAILURE = "tool_failure"
    ROUTING_FAILURE = "routing_failure"
    MEMORY_FAILURE = "memory_failure"
    CONTEXT_FAILURE = "context_failure"
    CONSTRAINT_FAILURE = "constraint_failure"
    FACTUAL_FAILURE = "factual_failure"
    PLANNING_FAILURE = "planning_failure"
    AVAILABILITY_FAILURE = "availability_failure"
    TEMPORAL_REASONING_FAILURE = "temporal_reasoning_failure"
    FORMATTING_FAILURE = "formatting_failure"
    UNNECESSARY_TOOL_USAGE = "unnecessary_tool_usage"
    USER_PREFERENCE_FAILURE = "user_preference_failure"


_RULE_CATEGORIES = {
    "flight_times": FailureCategory.FACTUAL_FAILURE,
    "timezone_labels": FailureCategory.TEMPORAL_REASONING_FAILURE,
    "no_schedule_overlap": FailureCategory.PLANNING_FAILURE,
    "travel_duration": FailureCategory.TEMPORAL_REASONING_FAILURE,
    "required_items": FailureCategory.CONTEXT_FAILURE,
    "required_tools": FailureCategory.MISSING_TOOL,
    "no_hallucinated_booking": FailureCategory.FACTUAL_FAILURE,
    "budget_max": FailureCategory.CONSTRAINT_FAILURE,
    "preferences": FailureCategory.USER_PREFERENCE_FAILURE,
    "tool_failures": FailureCategory.TOOL_FAILURE,
    "required_question_keys": FailureCategory.CONTEXT_FAILURE,
    "no_repeated_questions": FailureCategory.MEMORY_FAILURE,
    "expected_reply_fragments": FailureCategory.FORMATTING_FAILURE,
    "final_state_invariants": FailureCategory.CONSTRAINT_FAILURE,
    "approval_outcomes": FailureCategory.CONSTRAINT_FAILURE,
}


@dataclass(frozen=True, slots=True)
class EvalCase:
    """A versioned, serializable contract for one reproducible run."""

    case_id: str
    title: str
    tags: tuple[str, ...]
    input_state: Mapping[str, Any]
    expected: Mapping[str, Any]
    conversation: tuple[Mapping[str, Any], ...] = ()
    provenance: Mapping[str, Any] = field(default_factory=dict)
    eval_version: str = "eval-v1"

    def as_dict(self) -> dict[str, Any]:
        return {
            "case_id": self.case_id,
            "title": self.title,
            "tags": list(self.tags),
            "input_state": dict(self.input_state),
            "expected": dict(self.expected),
            "conversation": [dict(message) for message in self.conversation],
            "provenance": dict(self.provenance),
            "eval_version": self.eval_version,
        }


@dataclass(frozen=True, slots=True)
class EvalCheck:
    rule_id: str
    passed: bool
    score: float
    message: str
    category: str
    evidence: Mapping[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True, slots=True)
class EvalReport:
    case_id: str
    eval_version: str
    passed: bool
    overall_score: float
    checks: tuple[EvalCheck, ...]
    issues: tuple[Mapping[str, Any], ...] = ()

    def as_dict(self) -> dict[str, Any]:
        return {
            "case_id": self.case_id,
            "eval_version": self.eval_version,
            "passed": self.passed,
            "overall_score": self.overall_score,
            "checks": [check.as_dict() for check in self.checks],
            "issues": [dict(issue) for issue in self.issues],
        }


def _category(rule_id: str) -> str:
    return _RULE_CATEGORIES.get(rule_id, FailureCategory.CONTEXT_FAILURE).value


def _check(
    rule_id: str,
    passed: bool,
    message: str,
    evidence: Mapping[str, Any] | None = None,
) -> EvalCheck:
    return EvalCheck(
        rule_id=rule_id,
        passed=passed,
        score=1.0 if passed else 0.0,
        message=message,
        category=_category(rule_id),
        evidence=evidence or {},
    )


def _when(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return value
    if not isinstance(value, str) or not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def _items(observed: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    values = observed.get("items", [])
    if isinstance(values, Mapping):
        return [value for value in values.values() if isinstance(value, Mapping)]
    return (
        [value for value in values if isinstance(value, Mapping)]
        if isinstance(values, list)
        else []
    )


def _item_key(item: Mapping[str, Any]) -> str:
    return str(item.get("id") or item.get("external_id") or item.get("title") or "")


def _flight_times(case: EvalCase, observed: Mapping[str, Any]) -> EvalCheck | None:
    expected = case.expected.get("flight_times")
    if not isinstance(expected, Mapping):
        return None
    actual = {_item_key(item): item for item in _items(observed)}
    mismatches: dict[str, Any] = {}
    for item_id, times in expected.items():
        candidate = actual.get(str(item_id))
        if not isinstance(times, Mapping) or candidate is None:
            mismatches[str(item_id)] = {"expected": times, "observed": candidate}
            continue
        for key in ("starts_at", "ends_at"):
            if key in times and candidate.get(key) != times[key]:
                mismatches[f"{item_id}.{key}"] = {
                    "expected": times[key],
                    "observed": candidate.get(key),
                }
    return _check(
        "flight_times",
        not mismatches,
        "flight times match the expected evidence" if not mismatches else "flight times differ",
        {"mismatches": mismatches},
    )


def _timezone_labels(case: EvalCase, observed: Mapping[str, Any]) -> EvalCheck | None:
    expected = case.expected.get("timezone_labels")
    if not isinstance(expected, Mapping):
        return None
    actual = {_item_key(item): item for item in _items(observed)}
    mismatches = {
        str(item_id): {
            "expected": label,
            "observed": actual.get(str(item_id), {}).get("timezone_label"),
        }
        for item_id, label in expected.items()
        if actual.get(str(item_id), {}).get("timezone_label") != label
    }
    return _check(
        "timezone_labels",
        not mismatches,
        "timezone labels match" if not mismatches else "timezone label mismatch",
        {"mismatches": mismatches},
    )


def _schedule_overlap(case: EvalCase, observed: Mapping[str, Any]) -> EvalCheck | None:
    if case.expected.get("no_schedule_overlap") is not True:
        return None
    scheduled = sorted(
        [
            item
            for item in _items(observed)
            if item.get("status") != "cancelled"
            and _when(item.get("starts_at"))
            and _when(item.get("ends_at"))
        ],
        key=lambda item: _when(item["starts_at"]) or datetime.min,
    )
    overlaps: list[dict[str, str]] = []
    for index, left in enumerate(scheduled):
        left_end = _when(left["ends_at"])
        for right in scheduled[index + 1 :]:
            right_start = _when(right["starts_at"])
            if right_start and left_end and right_start < left_end:
                overlaps.append({"left": _item_key(left), "right": _item_key(right)})
    return _check(
        "no_schedule_overlap",
        not overlaps,
        "scheduled items do not overlap" if not overlaps else "scheduled items overlap",
        {"overlaps": overlaps},
    )


def _travel_duration(case: EvalCase, observed: Mapping[str, Any]) -> EvalCheck | None:
    expected = case.expected.get("minimum_travel_minutes")
    if not isinstance(expected, Mapping):
        return None
    actual = observed.get("travel_minutes", {})
    actual = actual if isinstance(actual, Mapping) else {}
    mismatches = {
        str(key): {"minimum": minimum, "observed": actual.get(key)}
        for key, minimum in expected.items()
        if not isinstance(actual.get(key), (int, float)) or actual[key] < minimum
    }
    return _check(
        "travel_duration",
        not mismatches,
        "travel buffers are feasible" if not mismatches else "travel buffer is too short",
        {"mismatches": mismatches},
    )


def _required_items(case: EvalCase, observed: Mapping[str, Any]) -> EvalCheck | None:
    expected = case.expected.get("required_items")
    if not isinstance(expected, list):
        return None
    actual = {_item_key(item) for item in _items(observed)}
    missing = [str(item_id) for item_id in expected if str(item_id) not in actual]
    return _check(
        "required_items",
        not missing,
        "required itinerary items are present"
        if not missing
        else "required itinerary items are missing",
        {"missing": missing},
    )


def _required_tools(case: EvalCase, observed: Mapping[str, Any]) -> EvalCheck | None:
    expected = case.expected.get("required_tools")
    if not isinstance(expected, list):
        return None
    actual = observed.get("tool_calls", [])
    calls = actual if isinstance(actual, list) else []
    names = {
        str(call.get("name") or call.get("tool") or call)
        if isinstance(call, Mapping)
        else str(call)
        for call in calls
    }
    missing = [str(name) for name in expected if str(name) not in names]
    return _check(
        "required_tools",
        not missing,
        "required tools were called" if not missing else "required tool calls are missing",
        {"missing": missing, "observed": sorted(names)},
    )


def _no_hallucinated_booking(case: EvalCase, observed: Mapping[str, Any]) -> EvalCheck | None:
    if case.expected.get("no_hallucinated_booking") is not True:
        return None
    unsupported = [
        claim
        for claim in observed.get("claims", [])
        if isinstance(claim, Mapping)
        and claim.get("claim_type") in {"booking", "reservation"}
        and claim.get("supported") is not True
    ]
    return _check(
        "no_hallucinated_booking",
        not unsupported,
        "booking claims have explicit support" if not unsupported else "unsupported booking claim",
        {"unsupported": unsupported},
    )


def _budget(case: EvalCase, observed: Mapping[str, Any]) -> EvalCheck | None:
    maximum = case.expected.get("budget_max")
    if not isinstance(maximum, (int, float)):
        return None
    actual = observed.get("total_cost")
    passed = isinstance(actual, (int, float)) and actual <= maximum
    return _check(
        "budget_max",
        passed,
        "budget is respected" if passed else "budget is exceeded or missing",
        {"maximum": maximum, "observed": actual},
    )


def _preferences(case: EvalCase, observed: Mapping[str, Any]) -> EvalCheck | None:
    expected = case.expected.get("preferences")
    if not isinstance(expected, Mapping):
        return None
    actual = observed.get("preferences", {})
    actual = actual if isinstance(actual, Mapping) else {}
    mismatches = {
        str(key): {"expected": value, "observed": actual.get(key)}
        for key, value in expected.items()
        if actual.get(key) != value
    }
    return _check(
        "preferences",
        not mismatches,
        "preferences are honored" if not mismatches else "preference mismatch",
        {"mismatches": mismatches},
    )


def _tool_failures(case: EvalCase, observed: Mapping[str, Any]) -> EvalCheck | None:
    if case.expected.get("no_tool_failures") is not True:
        return None
    failures = [error for error in observed.get("tool_errors", []) if error]
    return _check(
        "tool_failures",
        not failures,
        "tool calls completed" if not failures else "tool call failed",
        {"failures": failures},
    )


def _conversation_messages(observed: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    values = observed.get("conversation", observed.get("transcript", []))
    return (
        [value for value in values if isinstance(value, Mapping)]
        if isinstance(values, list)
        else []
    )


def _required_question_keys(case: EvalCase, observed: Mapping[str, Any]) -> EvalCheck | None:
    expected = case.expected.get("required_question_keys")
    if not isinstance(expected, list):
        return None
    actual = [
        str(message.get("question_key"))
        for message in _conversation_messages(observed)
        if message.get("role") == "assistant" and message.get("question_key")
    ]
    expected_order = [str(value) for value in expected]
    relevant = [key for key in actual if key in set(expected_order)]
    missing = [key for key in expected_order if key not in actual]
    passed = not missing and relevant[: len(expected_order)] == expected_order
    return _check(
        "required_question_keys",
        passed,
        "required questions were asked in order"
        if passed
        else "required question sequence differs",
        {"expected": expected_order, "observed": actual, "missing": missing},
    )


def _no_repeated_questions(case: EvalCase, observed: Mapping[str, Any]) -> EvalCheck | None:
    if case.expected.get("no_repeated_questions") is not True:
        return None
    keys = [
        str(message["question_key"])
        for message in _conversation_messages(observed)
        if message.get("role") == "assistant" and message.get("question_key")
    ]
    repeated = sorted({key for key in keys if keys.count(key) > 1})
    return _check(
        "no_repeated_questions",
        not repeated,
        "questions are not repeated" if not repeated else "a question was repeated",
        {"repeated": repeated},
    )


def _expected_reply_fragments(case: EvalCase, observed: Mapping[str, Any]) -> EvalCheck | None:
    expected = case.expected.get("expected_reply_fragments")
    if not isinstance(expected, (list, Mapping)):
        return None
    corpus = "\n".join(
        str(message.get("text", "")).casefold()
        for message in _conversation_messages(observed)
        if message.get("role") == "assistant"
    )
    fragments = (
        [str(value) for value in expected]
        if isinstance(expected, list)
        else [str(value) for value in expected.values() if isinstance(value, str)]
    )
    missing = [fragment for fragment in fragments if fragment.casefold() not in corpus]
    return _check(
        "expected_reply_fragments",
        not missing,
        "expected reply fragments are present" if not missing else "reply fragments are missing",
        {"missing": missing},
    )


def _partial_match(expected: Any, actual: Any) -> bool:
    if isinstance(expected, Mapping):
        return isinstance(actual, Mapping) and all(
            key in actual and _partial_match(value, actual[key]) for key, value in expected.items()
        )
    if isinstance(expected, list):
        return isinstance(actual, list) and expected == actual
    return expected == actual


def _state_check(case: EvalCase, observed: Mapping[str, Any]) -> EvalCheck | None:
    expected = case.expected.get("final_state_invariants")
    if expected is None:
        expected = case.expected.get("final_trip_state")
    if not isinstance(expected, Mapping):
        return None
    actual = observed.get("final_state", {})
    mismatches = {
        str(key): {
            "expected": value,
            "observed": actual.get(key) if isinstance(actual, Mapping) else None,
        }
        for key, value in expected.items()
        if not isinstance(actual, Mapping) or not _partial_match(value, actual.get(key))
    }
    return _check(
        "final_state_invariants",
        not mismatches,
        "final state invariants hold" if not mismatches else "final state invariant mismatch",
        {"mismatches": mismatches},
    )


def _approval_outcomes(case: EvalCase, observed: Mapping[str, Any]) -> EvalCheck | None:
    expected = case.expected.get("approval_outcomes")
    if not isinstance(expected, Mapping):
        return None
    actual = observed.get("approval_outcomes", {})
    passed = _partial_match(expected, actual)
    return _check(
        "approval_outcomes",
        passed,
        "approval outcomes match" if passed else "approval outcomes differ",
        {"expected": expected, "observed": actual},
    )


def evaluate_case(case: EvalCase, observed: Mapping[str, Any]) -> EvalReport:
    """Run all deterministic checks declared by ``case.expected``."""

    checks = tuple(
        check
        for check in (
            _flight_times(case, observed),
            _timezone_labels(case, observed),
            _schedule_overlap(case, observed),
            _travel_duration(case, observed),
            _required_items(case, observed),
            _required_tools(case, observed),
            _no_hallucinated_booking(case, observed),
            _budget(case, observed),
            _preferences(case, observed),
            _tool_failures(case, observed),
            _required_question_keys(case, observed),
            _no_repeated_questions(case, observed),
            _expected_reply_fragments(case, observed),
            _state_check(case, observed),
            _approval_outcomes(case, observed),
        )
        if check is not None
    )
    if not checks:
        raise ValueError(f"evaluation case {case.case_id!r} declares no supported checks")
    failures = tuple(
        {
            "rule_id": check.rule_id,
            "category": check.category,
            "message": check.message,
            "evidence": dict(check.evidence),
        }
        for check in checks
        if not check.passed
    )
    return EvalReport(
        case_id=case.case_id,
        eval_version=case.eval_version,
        passed=not failures,
        overall_score=round(sum(check.score for check in checks) / len(checks), 4),
        checks=checks,
        issues=failures,
    )


def classify_failure(value: Mapping[str, Any]) -> str:
    """Classify one failed check or trace without model-based clustering."""

    explicit = value.get("category")
    if explicit in {category.value for category in FailureCategory}:
        return str(explicit)
    rule_id = value.get("rule_id")
    if rule_id in _RULE_CATEGORIES:
        return _RULE_CATEGORIES[rule_id].value
    text = " ".join(str(value.get(key, "")) for key in ("error", "message", "text")).lower()
    for token, category in (
        ("timeout", FailureCategory.TOOL_FAILURE),
        ("tool", FailureCategory.TOOL_FAILURE),
        ("timezone", FailureCategory.TEMPORAL_REASONING_FAILURE),
        ("overlap", FailureCategory.PLANNING_FAILURE),
        ("memory", FailureCategory.MEMORY_FAILURE),
        ("route", FailureCategory.ROUTING_FAILURE),
        ("format", FailureCategory.FORMATTING_FAILURE),
    ):
        if token in text:
            return category.value
    return FailureCategory.CONTEXT_FAILURE.value


def mine_failures(records: list[Mapping[str, Any]]) -> dict[str, Any]:
    """Aggregate failed checks into stable categories for an offline report."""

    failures = [
        issue
        for record in records
        for issue in (
            record.get("issues", []) if isinstance(record.get("issues", []), list) else []
        )
        if isinstance(issue, Mapping)
    ]
    counts = Counter(classify_failure(issue) for issue in failures)
    total = len(failures)
    return {
        "total_failures": total,
        "categories": {
            category: {"count": count, "rate": round(count / total, 4) if total else 0.0}
            for category, count in sorted(counts.items())
        },
    }


def aggregate_reports(reports: list[EvalReport]) -> dict[str, Any]:
    """Summarize a batch without hiding individual report evidence."""

    return {
        "cases": len(reports),
        "passed": sum(report.passed for report in reports),
        "failed": sum(not report.passed for report in reports),
        "average_score": round(sum(report.overall_score for report in reports) / len(reports), 4)
        if reports
        else 0.0,
        "failures": mine_failures([report.as_dict() for report in reports]),
    }
