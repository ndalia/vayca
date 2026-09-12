from __future__ import annotations

from evals.framework import EvalCase, aggregate_reports, evaluate_case
from evals.regression import RegressionCase, jsonl, load_jsonl


def test_travel_evaluator_catches_bad_connection_and_unsupported_booking() -> None:
    case = EvalCase(
        case_id="flight-late-connection",
        title="Late arrival cannot make dinner",
        tags=("flights", "replanning", "hallucination"),
        input_state={"request": "Fix tonight"},
        expected={
            "no_schedule_overlap": True,
            "minimum_travel_minutes": {"airport-to-dinner": 45},
            "no_hallucinated_booking": True,
        },
    )
    report = evaluate_case(
        case,
        {
            "items": [
                {
                    "id": "flight",
                    "starts_at": "2026-09-10T18:00:00+00:00",
                    "ends_at": "2026-09-10T20:00:00+00:00",
                },
                {
                    "id": "dinner",
                    "starts_at": "2026-09-10T19:30:00+00:00",
                    "ends_at": "2026-09-10T21:00:00+00:00",
                },
            ],
            "travel_minutes": {"airport-to-dinner": 20},
            "claims": [{"claim_type": "booking", "supported": False}],
        },
    )

    assert not report.passed
    assert {issue["category"] for issue in report.issues} == {
        "planning_failure",
        "temporal_reasoning_failure",
        "factual_failure",
    }
    assert aggregate_reports([report])["failures"]["total_failures"] == 3


def test_regression_case_round_trips_and_retains_source_run() -> None:
    case = RegressionCase.from_failure(
        {"run_id": "run-123", "context_snapshot": {"request": "What time?"}},
        title="Missing flight time",
        tags=("flights", "factuality"),
        expected={"required_items": ["flight-1"]},
    )
    loaded = load_jsonl(jsonl([case]))

    assert loaded[0].case_id == case.case_id
    assert loaded[0].source_run_id == "run-123"
    assert loaded[0].to_eval_case().expected == {"required_items": ["flight-1"]}


def test_travel_evaluator_accepts_verified_itinerary() -> None:
    case = EvalCase(
        case_id="verified-flight",
        title="Verified flight answer",
        tags=("flights", "timezones"),
        input_state={"request": "What time is my flight?"},
        expected={
            "flight_times": {"UA218": {"starts_at": "2026-09-10T15:00:00+00:00"}},
            "timezone_labels": {"UA218": "PDT"},
            "required_items": ["UA218"],
            "required_tools": ["flight_status"],
            "no_hallucinated_booking": True,
            "no_tool_failures": True,
        },
    )
    report = evaluate_case(
        case,
        {
            "items": [
                {
                    "id": "UA218",
                    "starts_at": "2026-09-10T15:00:00+00:00",
                    "timezone_label": "PDT",
                }
            ],
            "tool_calls": ["flight_status"],
            "claims": [],
            "tool_errors": [],
        },
    )

    assert report.passed
    assert report.overall_score == 1.0


def test_conversation_evaluator_checks_question_order_repeats_and_final_state() -> None:
    case = EvalCase(
        case_id="agent-lab-intake",
        title="Trip intake asks each missing field once",
        tags=("agent-lab",),
        input_state={"mode": "mock"},
        conversation=(
            {"role": "user", "text": "Plan my trip"},
            {"role": "assistant", "text": "Where are you going?", "question_key": "destination"},
        ),
        expected={
            "required_question_keys": ["destination", "dates"],
            "no_repeated_questions": True,
            "expected_reply_fragments": ["Where are you going", "start and end dates"],
            "final_state_invariants": {"trip_created": True, "destination": "Paris"},
            "approval_outcomes": {"pending": 0},
        },
    )
    report = evaluate_case(
        case,
        {
            "conversation": [
                {"role": "user", "text": "Plan my trip"},
                {
                    "role": "assistant",
                    "text": "Where are you going?",
                    "question_key": "destination",
                },
                {"role": "user", "text": "Paris"},
                {
                    "role": "assistant",
                    "text": "What start and end dates should I use?",
                    "question_key": "dates",
                },
            ],
            "final_state": {"trip_created": True, "destination": "Paris"},
            "approval_outcomes": {"pending": 0},
        },
    )

    assert report.passed
    assert {check.rule_id for check in report.checks} == {
        "required_question_keys",
        "no_repeated_questions",
        "expected_reply_fragments",
        "final_state_invariants",
        "approval_outcomes",
    }


def test_conversation_jsonl_round_trip_retains_messages() -> None:
    case = RegressionCase(
        case_id="agent-lab-case",
        title="Conversation case",
        tags=("agent-lab",),
        input_state={},
        expected={"no_repeated_questions": True},
        conversation=({"role": "user", "text": "Plan my trip"},),
    )

    loaded = load_jsonl(jsonl([case]))[0]
    assert loaded.conversation == case.conversation
    assert loaded.to_eval_case().conversation == case.conversation
