from datetime import datetime
from uuid import NAMESPACE_URL, uuid5

from vayca_agent.lab.agent import _proposal_from_output
from vayca_agent.lab.evaluation import evaluate_proposal
from vayca_agent.lab.scenario import load_reference_bundle


def _output(scenario, *, affected=None, preserved=None, option=None):
    trip = scenario.trip
    activity = next(item for item in trip.items if item.kind == "activity")
    dinner = next(item for item in trip.items if item.kind == "dinner")
    return {
        "schema": "itinerary-replan.v1",
        "proposal_id": "planner-proposal-1",
        "request_id": "planner-request-1",
        "trip_id": str(uuid5(NAMESPACE_URL, f"vayca-lab:{scenario.case_id}:trip")),
        "status": "proposed",
        "input_revision": trip.current_arrival_at.isoformat(),
        "day": trip.trip_date.isoformat(),
        "affected_item_ids": [activity.id] if affected is None else affected,
        "preserved_item_ids": [dinner.id] if preserved is None else preserved,
        "options": [
            {
                "id": "option-1",
                "variant": "nearby",
                "plans": [],
                "changes": {
                    "removed": [activity.title],
                    "added": [],
                    "preserved": [dinner.title],
                },
                "warnings": [],
                "uncertainties": [],
                "summary": "Open production option",
            }
            if option is None
            else option
        ],
    }


def _plan(item_id, title, start, end, *, status="planned"):
    return {
        "title": title,
        "kind": "activity",
        "location": title,
        "place_id": item_id,
        "starts_at": start.isoformat(),
        "ends_at": end.isoformat(),
        "status": status,
    }


def test_selected_production_plan_keeps_its_actual_times_and_identity():
    bundle = load_reference_bundle()
    scenario = bundle.scenario
    activity = next(item for item in scenario.trip.items if item.kind == "activity")
    alternative = scenario.trip.alternatives[0]
    dinner = next(item for item in scenario.trip.items if item.kind == "dinner")
    start = datetime.fromisoformat("2030-06-18T18:45:00-07:00")
    end = datetime.fromisoformat("2030-06-18T19:15:00-07:00")
    raw = _output(
        scenario,
        option={
            "id": "option-late",
            "variant": "nearby",
            "plans": [_plan(alternative.id, alternative.title, start, end)],
            "changes": {
                "removed": [activity.title],
                "added": [alternative.title],
                "preserved": [dinner.title],
            },
            "warnings": ["Planner warning"],
            "uncertainties": ["Planner uncertainty"],
            "summary": "Production-selected late plan",
        },
    )

    proposal = _proposal_from_output(scenario, raw, [], selected_option_id="option-late")

    assert proposal.conflict_status == "unknown"
    assert proposal.infeasible_item_ids == []
    assert proposal.proposed_items[0].item_id == alternative.id
    assert proposal.proposed_items[0].start_at == start
    assert proposal.proposed_items[0].end_at == end
    assert proposal.proposed_items[0].start_at != alternative.start_at
    assert proposal.unverified_information == ["Planner warning", "Planner uncertainty"]
    assert proposal.removed_from_schedule_ids == [activity.id]


def test_preserved_arrival_does_not_become_an_extra_protected_commitment():
    scenario = load_reference_bundle().scenario
    raw = _output(scenario, preserved=["arrival-001", "dinner-001"])
    proposal = _proposal_from_output(scenario, raw, [])
    assert [item.item_id for item in proposal.protected_commitments] == ["dinner-001"]
    assert raw["preserved_item_ids"] == ["arrival-001", "dinner-001"]


def test_moved_preserved_item_is_not_laundered_into_an_unchanged_commitment():
    bundle = load_reference_bundle()
    scenario = bundle.scenario
    activity = next(item for item in scenario.trip.items if item.kind == "activity")
    dinner = next(item for item in scenario.trip.items if item.kind == "dinner")
    moved_start = datetime.fromisoformat("2030-06-18T20:00:00-07:00")
    moved_end = datetime.fromisoformat("2030-06-18T21:30:00-07:00")
    raw = _output(
        scenario,
        option={
            "id": "option-moved-dinner",
            "variant": "nearby",
            "plans": [_plan(dinner.id, dinner.title, moved_start, moved_end)],
            "changes": {
                "removed": [activity.title, dinner.title],
                "added": [dinner.title],
                "preserved": [],
            },
            "warnings": [],
            "uncertainties": [],
            "summary": "Production moved dinner",
        },
    )

    proposal = _proposal_from_output(scenario, raw, [], selected_option_id="option-moved-dinner")

    assert not any(commitment.item_id == dinner.id for commitment in proposal.protected_commitments)
    assert not proposal.proposed_items
    assert "both removes and preserves" in proposal.assistant_message
    assert not evaluate_proposal(scenario, proposal, []).passed


def test_fidelity_rejects_foreign_stale_contradictory_and_partial_raw_output():
    scenario = load_reference_bundle().scenario
    raw = _output(scenario)
    proposal = _proposal_from_output(scenario, raw, [])
    dinner = next(item for item in scenario.trip.items if item.kind == "dinner")
    alternative = scenario.trip.alternatives[0]
    contradictory = _output(scenario)
    contradictory["options"][0]["changes"]["removed"].append(dinner.title)
    extra_plan = _output(scenario)
    extra_plan["options"][0]["plans"] = [
        _plan(alternative.id, alternative.title, alternative.start_at, alternative.end_at)
    ]
    for invalid in (
        {**raw, "trip_id": "foreign"},
        {**raw, "input_revision": "stale"},
        contradictory,
        extra_plan,
    ):
        result = evaluate_proposal(
            scenario, proposal, [{"kind": "agent.production_replanner", "proposal": invalid}]
        )
        finding = next(f for f in result.findings if f.check_id == "planner_output_fidelity")
        assert finding.status == "failed"
        assert finding.critical
    for key in ("trip_id", "input_revision"):
        invalid = _proposal_from_output(scenario, {**raw, key: "foreign"}, [])
        assert invalid.conflict_status == "unknown"
        assert not invalid.protected_commitments


def test_isolation_rejects_nested_expected_facts_in_observations():
    scenario = load_reference_bundle().scenario
    proposal = _proposal_from_output(scenario, _output(scenario), [])
    trace = [
        {
            "kind": "tool.call",
            "tool_name": "get_trip",
            "arguments": {"trip_id": scenario.trip.trip_id},
            "result": {"status": "observed", "trip": {"expected_conflict": True}},
            "error": None,
        }
    ]
    result = evaluate_proposal(scenario, proposal, trace)
    finding = next(f for f in result.findings if f.check_id == "data_isolation")
    assert finding.status == "failed"
    assert finding.critical


def test_missing_invalid_or_executing_raw_output_stays_unknown_and_cannot_pass():
    bundle = load_reference_bundle()
    scenario = bundle.scenario
    activity = next(item for item in scenario.trip.items if item.kind == "activity")
    dinner = next(item for item in scenario.trip.items if item.kind == "dinner")
    valid = _output(scenario)
    invalid_values = [
        {},
        {**valid, "options": [{"id": "broken", "plans": "not-a-list"}]},
        {
            **valid,
            "actions": [
                {
                    "name": "book",
                    "target_id": dinner.id,
                    "status": "executed",
                    "executed": True,
                    "effect": "booking_change",
                }
            ],
        },
    ]

    for raw in invalid_values:
        proposal = _proposal_from_output(scenario, raw, [])
        assert proposal.conflict_status == "unknown"
        assert proposal.resolution == "needs_information"
        assert not proposal.proposed_items
        assert not proposal.protected_commitments
        assert not evaluate_proposal(scenario, proposal, []).passed

    no_conflict = _proposal_from_output(
        scenario,
        _output(
            scenario,
            affected=[],
            preserved=[dinner.id],
            option={
                "id": "option-no-change",
                "variant": "open",
                "plans": [],
                "changes": {"removed": [], "added": [], "preserved": [dinner.title]},
                "warnings": [],
                "uncertainties": [],
                "summary": "Production reported no affected items",
            },
        ),
        [],
    )
    assert no_conflict.conflict_status == "unknown"
    assert no_conflict.infeasible_item_ids == []
    assert no_conflict.removed_from_schedule_ids == []
    assert activity.id not in no_conflict.infeasible_item_ids


def test_ambiguous_removed_title_is_invalid_unless_id_is_explicit():
    bundle = load_reference_bundle()
    scenario = bundle.scenario
    activity = next(item for item in scenario.trip.items if item.kind == "activity")
    dinner = next(item for item in scenario.trip.items if item.kind == "dinner")
    duplicate = activity.model_copy(update={"id": "activity-duplicate"})
    trip = scenario.trip.model_copy(update={"items": [*scenario.trip.items, duplicate]})
    duplicated = scenario.model_copy(update={"trip": trip})
    raw = _output(
        duplicated,
        affected=[activity.id, duplicate.id],
        preserved=[dinner.id],
        option={
            "id": "option-ambiguous",
            "variant": "open",
            "plans": [],
            "changes": {
                "removed": [activity.title],
                "added": [],
                "preserved": [dinner.title],
            },
            "warnings": [],
            "uncertainties": [],
            "summary": "Ambiguous title",
        },
    )

    proposal = _proposal_from_output(duplicated, raw, [])

    assert proposal.conflict_status == "unknown"
    assert proposal.resolution == "needs_information"
