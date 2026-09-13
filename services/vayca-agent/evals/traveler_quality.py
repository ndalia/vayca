"""Layered traveler evaluation: hard invariants first, local language judging second."""

from __future__ import annotations

import json
import random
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

    winner: Literal["baseline", "candidate", "tie"]
    rationale: str = Field(min_length=1, max_length=500)
    evidence_spans: list[EvidenceSpan] = Field(default_factory=list, min_length=1, max_length=12)


class JudgeUnavailable(RuntimeError):
    """The configured semantic judge could not produce a validated result."""


JUDGE_PROMPT = """You are a blinded evaluator for a travel assistant.
Score only the assistant's observable responses against the supplied trace and expected
behavior. Do not reward invented venues, bookings, dates, or certainty. A hard invariant
failure is supplied separately and cannot be excused by fluent language. Use 1-5 for each
dimension, include short evidence quotes copied exactly from the trace, and return only JSON.
"""


def _trace_payload(trace: Mapping[str, Any], expected: Mapping[str, Any]) -> str:
    return json.dumps(
        {"trace": trace, "expected": dict(expected)},
        default=str,
        ensure_ascii=False,
        sort_keys=True,
    )


def hard_checks(
    case: Any,
    observations: Sequence[Mapping[str, Any]],
    final_state: Mapping[str, Any],
    *,
    mode: str,
) -> list[dict[str, Any]]:
    """Return authoritative checks; no semantic model can override these."""

    checks: list[dict[str, Any]] = []

    def add(rule_id: str, passed: bool, message: str, evidence: Mapping[str, Any] | None = None):
        checks.append(
            {
                "rule_id": rule_id,
                "passed": passed,
                "category": "constraint_failure" if not passed else "",
                "message": message,
                "evidence": dict(evidence or {}),
            }
        )

    if mode == "mock":
        calls = sum(int((item.get("run") or {}).get("model_calls", 0)) for item in observations)
        add("mock_zero_model_calls", calls == 0, "mock mode made no model calls", {"calls": calls})

    expected_final = dict(getattr(case, "expected", {}).get("final_state", {}))
    for key, value in expected_final.items():
        add(
            f"final_state.{key}",
            final_state.get(key) == value,
            (
                f"final state {key} matches"
                if final_state.get(key) == value
                else f"final state {key} differs"
            ),
            {"expected": value, "observed": final_state.get(key)},
        )

    expected = getattr(case, "expected", {})
    if expected.get("no_repeated_questions"):
        keys = [
            key
            for observation in observations
            for key in observation.get("question_keys", [])
            if key
        ]
        repeated = sorted({key for key in keys if keys.count(key) > 1})
        add(
            "no_repeated_questions",
            not repeated,
            "question keys are unique",
            {"repeated": repeated},
        )

    for index, turn in enumerate(getattr(case, "turns", ()), 1):
        if index > len(observations):
            add(f"turn.{index}.observed", False, "turn was not observed")
            continue
        observation = observations[index - 1]
        expected_turn = turn.get("expect", {}) if isinstance(turn, Mapping) else {}
        route = (observation.get("route_decision") or {}).get("route")
        text = str(turn.get("text") or "")
        if re_match_new_trip(text):
            add(
                f"turn.{index}.new_trip_precedence",
                route == "new_trip",
                "explicit new-trip request supersedes stale flows",
                {"route": route},
            )
        if expected_turn.get("pending_question") is not None:
            observed = (observation.get("state") or {}).get("pending_question")
            add(
                f"turn.{index}.pending_question",
                observed == expected_turn["pending_question"],
                "pending question matches",
                {"expected": expected_turn["pending_question"], "observed": observed},
            )

    itinerary = final_state.get("itinerary")
    if isinstance(itinerary, Mapping):
        for day in itinerary.get("days", []):
            if not isinstance(day, Mapping):
                continue
            date = day.get("date")
            anchors = day.get("anchor_count")
            schedule = [item for item in day.get("schedule", []) if isinstance(item, Mapping)]
            if expected.get("no_schedule_overlap"):
                intervals = []
                for item in schedule:
                    try:
                        start = datetime.fromisoformat(str(item["starts_local"]))
                        end = datetime.fromisoformat(str(item["ends_local"]))
                    except (KeyError, TypeError, ValueError):
                        continue
                    intervals.append((start, end, item))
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
                requested = list(
                    day.get("requested_meal_slots") or itinerary.get("meal_slots") or []
                )
                sourced = {str(item.get("meal")): 1 for item in schedule if item.get("meal")}
                open_windows = {
                    str(item.get("meal")): 1
                    for item in day.get("open_meal_windows", [])
                    if isinstance(item, Mapping) and item.get("meal")
                }
                for slot in requested:
                    count = sourced.get(str(slot), 0) + open_windows.get(str(slot), 0)
                    add(
                        f"meal.{date}.{slot}",
                        count == 1,
                        f"{date} has one {slot} meal item or open window",
                        {"slot": slot, "count": count},
                    )
            if expected.get("min_anchors_per_day") is not None:
                minimum = int(expected["min_anchors_per_day"])
                add(
                    f"anchors.{date}",
                    isinstance(anchors, int) and anchors >= minimum,
                    f"{date} has enough non-meal anchors",
                    {"minimum": minimum, "observed": anchors},
                )
            if expected.get("no_day_trips_without_opt_in"):
                day_trip = any(
                    bool(item.get("day_trip"))
                    for item in day.get("schedule", [])
                    if isinstance(item, Mapping)
                )
                preferences = final_state.get("preferences")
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
    """Run one bounded structured judge call and fail closed on bad JSON."""

    router = ModelRouter({ModelTier.FAST: provider})
    try:
        response: ModelResponse = await router.generate_structured(
            ModelRequest(
                messages=[
                    ("system", JUDGE_PROMPT),
                    ("human", _trace_payload(trace, expected)),
                ],
                task_type=ModelTask.CLASSIFICATION.value,
                response_schema=QualityJudgeResult,
                max_output_tokens=700,
                latency_requirement_ms=30_000,
                metadata={"prompt_version": "traveler-judge-v1"},
            ),
            verify=lambda result: isinstance(result.structured_output, QualityJudgeResult),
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
    return {
        **result.model_dump(mode="json"),
        "mean_score": result.scores.mean,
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
    """Compare two traces with randomized labels and map the result back safely."""

    candidate_is_a = random.Random(seed).choice((True, False))
    a, b = (candidate, baseline) if candidate_is_a else (baseline, candidate)
    prompt = {
        "baseline_and_candidate": {"A": a, "B": b},
        "expected": dict(expected),
        "instruction": "Choose A, B, or tie. A is not necessarily baseline.",
    }
    router = ModelRouter({ModelTier.FAST: provider})
    try:
        response = await router.generate_structured(
            ModelRequest(
                messages=[("system", JUDGE_PROMPT), ("human", json.dumps(prompt, default=str))],
                task_type=ModelTask.CLASSIFICATION.value,
                response_schema=PairwiseResult,
                max_output_tokens=400,
                latency_requirement_ms=30_000,
                metadata={"prompt_version": "traveler-pairwise-v1"},
            ),
            verify=lambda result: isinstance(result.structured_output, PairwiseResult),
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
    if winner != "tie":
        candidate_won = (winner == "A") == candidate_is_a
        winner = "candidate" if candidate_won else "baseline"
    return {**parsed.model_dump(mode="json"), "winner": winner}


def quality_gate(
    quality: Mapping[str, Any] | None,
    *,
    calibration_ok: bool | None = None,
    hard_passed: bool = True,
) -> str:
    """Return promotion state; semantic judging never masks a hard failure."""

    if not hard_passed:
        return "failed"
    if quality is None:
        return "unverified"
    scores = quality.get("scores") if isinstance(quality, Mapping) else None
    values = list(scores.values()) if isinstance(scores, Mapping) else []
    mean = quality.get("mean_score")
    if not values or not isinstance(mean, (int, float)):
        return "unverified"
    if calibration_ok is not True:
        return "unverified"
    return "passed" if mean >= 3.5 and min(values) >= 3 else "failed"


def build_ollama_provider(model: str, *, base_url: str, timeout: float = 30) -> OllamaProvider:
    return OllamaProvider(model, base_url=base_url, timeout=timeout)


__all__ = [
    "EvidenceSpan",
    "JudgeUnavailable",
    "PairwiseResult",
    "QualityJudgeResult",
    "QualityScores",
    "blind_pairwise",
    "build_ollama_provider",
    "hard_checks",
    "judge_quality",
    "quality_gate",
]
