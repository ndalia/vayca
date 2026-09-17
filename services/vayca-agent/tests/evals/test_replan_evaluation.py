from __future__ import annotations

from collections import Counter
from zoneinfo import ZoneInfo

from evals.replan_evaluation import (
    SCENARIO_COUNT,
    SPLIT_COUNTS,
    cases,
    evaluate_replan_case,
    generate_replan_scenarios,
    run_case,
)

from vayca_agent.services.itinerary_replanning import (
    ReplanIntent,
    _affected_items,
    parse_replan_request,
)


def _by_kind(kind: str):
    return next(case for case in generate_replan_scenarios() if case.context["kind"] == kind)


def test_catalog_is_deterministic_authored_and_split_by_family() -> None:
    first = generate_replan_scenarios()
    second = generate_replan_scenarios()

    assert first == second
    assert len(first) == SCENARIO_COUNT
    assert Counter(case.split for case in first) == SPLIT_COUNTS
    assert len({case.request for case in first}) == SCENARIO_COUNT
    assert {case.context["kind"] for case in first if case.split == "test"} == {
        "targeted",
        "early_arrival",
        "fixed_reservation",
        "meal_cuisine",
    }


def test_candidate_inputs_exclude_gold_and_resolve_by_stable_id() -> None:
    record = cases()[0]
    assert set(record) == {"id", "split", "message", "view", "day", "now"}
    assert not any("expected" in key or "gold" in key for key in record)

    honest = run_case(record)
    poisoned = run_case(
        {
            **record,
            "expected_affected_ids": ["every-item"],
            "expected_protected_ids": [],
            "expected_intent": {"tired": True},
        }
    )
    assert poisoned["score"] == honest["score"]
    assert poisoned["deterministic_metrics"] == honest["deterministic_metrics"]
    assert "expected_affected_ids" not in poisoned["trace"]


def test_candidate_feedback_redacts_gold_item_ids() -> None:
    case = next(case for case in generate_replan_scenarios() if case.context["kind"] == "baseline")
    result = run_case(case)

    for item_id in (*case.expected_affected_ids, *case.expected_protected_ids):
        assert item_id not in result["textual_feedback"]
        assert item_id not in " ".join(result["hard_failures"])
    assert "hard_failure_categories" in result["trace"]
    assert "hard_failures" not in result["trace"]


def test_authored_dependency_gold_covers_context_constraints() -> None:
    budget = _by_kind("budget_exclusion")
    closed = _by_kind("closed_attraction")
    cancelled = _by_kind("cancellation")
    targeted = _by_kind("targeted")

    assert "museum" in budget.expected_affected_ids
    assert "paid-attraction" in budget.expected_affected_ids
    assert "museum" in closed.expected_affected_ids
    assert "gallery" in cancelled.expected_affected_ids
    assert set(targeted.expected_affected_ids) == {"market", "museum"}
    assert "dinner" in budget.expected_protected_ids
    assert "dinner" in closed.expected_protected_ids


def test_late_gold_covers_all_remaining_events_in_the_period() -> None:
    late_cases = [case for case in generate_replan_scenarios() if "running late" in case.request]
    assert late_cases

    for case in late_cases:
        affected = set(case.expected_affected_ids)
        if case.context["period"] == "morning":
            assert {"breakfast", "walk"} <= affected
        elif case.context["period"] == "afternoon":
            assert {"lunch", "market", "museum"} <= affected
        else:
            assert {"show"} <= affected


def test_budget_gold_has_remaining_cost_evidence() -> None:
    spent = _by_kind("unexpected_spend")
    spent_rows = {str(row["id"]): row for row in spent.view["items"]}
    assert spent_rows["museum"]["remaining_cost_amount"] > 0
    assert spent_rows["show"]["remaining_cost_amount"] > 0
    assert all(
        row.get("remaining_cost_amount") == 0
        for item_id, row in spent_rows.items()
        if item_id not in {"museum", "show"}
    )

    excluded = _by_kind("budget_exclusion")
    excluded_rows = {str(row["id"]): row for row in excluded.view["items"]}
    assert excluded_rows["museum"]["remaining_cost_amount"] > 0
    assert excluded_rows["paid-attraction"]["remaining_cost_amount"] > 0
    assert all(
        row.get("remaining_cost_amount") == 0
        for item_id, row in excluded_rows.items()
        if item_id not in {"museum", "paid-attraction"}
    )


def test_agenda_fixture_exposes_walking_evidence_for_gold_dependencies() -> None:
    case = _by_kind("baseline")
    rows = {str(row["id"]): row for row in case.view["items"]}

    assert rows["walk"]["walking_minutes"] >= 30
    assert rows["market"]["walking_minutes"] >= 30
    assert rows["show"]["walking_minutes"] >= 30
    assert rows["lunch"]["walking_minutes"] <= 10
    assert rows["museum"]["walking_minutes"] <= 15


def test_canonical_ramen_case_has_local_13_00_and_keeps_fixed_dinner() -> None:
    case = next(case for case in generate_replan_scenarios() if case.context["canonical"])
    local_now = case.now.astimezone(ZoneInfo(case.context["timezone"]))

    assert case.request == (
        "I'm exhausted. I don't want to walk much anymore, and I'm craving ramen tonight."
    )
    assert (local_now.hour, local_now.minute) == (13, 0)
    assert set(case.expected_affected_ids) == {"market", "show"}
    assert "dinner" in case.expected_protected_ids
    assert "meal_cuisine" in case.unsupported_constraints


def test_run_case_uses_actual_parser_and_affected_item_policy() -> None:
    case = next(
        case
        for case in generate_replan_scenarios()
        if case.context["kind"] == "baseline" and case.expected_affected_ids
    )
    intent = parse_replan_request(case.request)
    assert intent is not None
    expected_affected, expected_preserved = _affected_items(case.view, case.day, intent, case.now)
    result = evaluate_replan_case(case)

    assert result.affected_ids == tuple(str(item["id"]) for item in expected_affected)
    assert result.preserved_ids == tuple(str(item["id"]) for item in expected_preserved)
    assert {"flight", "hotel", "dinner"}.isdisjoint(result.affected_ids)


def test_collateral_change_rate_is_exposed_as_lower_is_better() -> None:
    case = next(case for case in generate_replan_scenarios() if case.context["kind"] == "baseline")
    result = evaluate_replan_case(case)

    rate = result.metrics["collateral_change_rate"]
    assert 0.0 <= rate <= 1.0
    assert result.metrics["collateral"] == round(1.0 - rate, 3)
    assert "collateral_change_rate" in run_case(case)["deterministic_metrics"]


def test_empty_or_malformed_intent_cannot_pass_by_preserving_everything() -> None:
    case = next(case for case in generate_replan_scenarios() if case.expected_affected_ids)
    empty = ReplanIntent(raw="replan", preserve_terms=[])
    result = run_case(case, intent_override=empty)

    assert result["hard_constraint_pass"] is False
    assert result["score"] == 0.0
    assert result["hard_failures"]
    assert "intent_constraint_mismatch" not in result["hard_failures"]


def test_parser_rejection_reports_unchanged_selection_without_rewarding_a_pass(monkeypatch) -> None:
    case = next(case for case in generate_replan_scenarios() if case.expected_affected_ids)
    monkeypatch.setattr("evals.replan_evaluation.parse_replan_request", lambda _: None)

    result = evaluate_replan_case(case)

    assert result.hard_passed is False
    assert result.metrics["preservation"] == 1.0
    assert result.metrics["collateral_change_rate"] == 0.0
    assert result.metrics["recall"] == 0.0
    assert result.score == 0.0


def test_invalid_schedule_is_a_hard_failure_when_fixture_is_corrupted() -> None:
    case = next(case for case in generate_replan_scenarios() if case.expected_affected_ids)
    corrupted = {**case.view, "items": [dict(case.view["items"][0]), dict(case.view["items"][1])]}
    corrupted["items"][1]["starts_local"] = corrupted["items"][0]["starts_local"]
    corrupted_case = case.__class__(
        case_id=case.case_id,
        split=case.split,
        request=case.request,
        view=corrupted,
        day=case.day,
        now=case.now,
        expected_affected_ids=case.expected_affected_ids,
        expected_protected_ids=case.expected_protected_ids,
        movable_ids=case.movable_ids,
        unsupported_constraints=case.unsupported_constraints,
        expected_intent=case.expected_intent,
        context=case.context,
    )
    result = evaluate_replan_case(corrupted_case)

    assert result.hard_passed is False
    assert "invalid_schedule_fixture" in result.hard_failures


def test_hash_binds_all_scoring_inputs_and_noncanonical_inputs_are_rejected():
    from dataclasses import replace

    import pytest

    case = generate_replan_scenarios()[0]
    assert (
        replace(case, split="train" if case.split != "train" else "test").case_hash
        != case.case_hash
    )
    assert replace(case, movable_ids=("changed",)).case_hash != case.case_hash
    assert replace(case, unsupported_constraints=("changed",)).case_hash != case.case_hash
    with pytest.raises(ValueError, match="seed 17"):
        cases(seed=99)
    with pytest.raises(ValueError, match="fixed benchmark"):
        run_case({**case.as_input(), "message": "a different request"})
