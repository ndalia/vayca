from __future__ import annotations

import json
from datetime import timedelta

import pytest

from vayca_agent.lab.client import IsolatedMcpEnvironment
from vayca_agent.lab.evaluation import evaluate_proposal
from vayca_agent.lab.models import GeneratedCaseConfig, LabProposal, LabTrip
from vayca_agent.lab.runner import run_case
from vayca_agent.lab.scenario import (
    CASCADING_FAMILY_ID,
    FixtureValidationError,
    derive_feasibility,
    generate_cases,
    list_simulation_families,
    load_reference_bundle,
    validate_scenario,
)
from vayca_agent.lab.trace import TraceRecorder


def test_family_registry_and_cascade_generation_are_explicit_and_reproducible():
    families = list_simulation_families()
    assert [family["id"] for family in families] == [
        "delayed_arrival_family_v1",
        CASCADING_FAMILY_ID,
    ]
    config = GeneratedCaseConfig(family_id=CASCADING_FAMILY_ID, seed=7, count=3)
    first = generate_cases(config)
    second = generate_cases(config)

    assert len(first) == 3
    assert [bundle.scenario.model_dump(mode="json") for bundle in first] == [
        bundle.scenario.model_dump(mode="json") for bundle in second
    ]
    for bundle in first:
        scenario = bundle.scenario
        feasibility = validate_scenario(scenario, bundle.expectations)
        assert scenario.family_id == CASCADING_FAMILY_ID
        assert feasibility.original_feasible
        assert feasibility.infeasible_item_ids == (
            "activity-cascade-001",
            "activity-cascade-002",
        )
        assert {item.id for item in scenario.trip.alternatives} == {
            "alternative-cascade-001",
            "alternative-cascade-002",
        }


def test_cascade_original_feasibility_requires_adjacent_route_chain():
    bundle = generate_cases(GeneratedCaseConfig(family_id=CASCADING_FAMILY_ID, seed=7, count=1))[0]
    scenario = bundle.scenario
    routes = [
        route
        for route in scenario.trip.routes
        if (route.origin_id, route.destination_id)
        != ("activity-cascade-001", "activity-cascade-002")
    ]
    mutated_trip = scenario.trip.model_copy(update={"routes": routes})
    mutated = scenario.model_copy(update={"trip": mutated_trip})

    assert not derive_feasibility(mutated).original_feasible
    with pytest.raises(FixtureValidationError, match="original itinerary"):
        validate_scenario(mutated)

    impossible_routes = [
        route.model_copy(update={"travel_minutes": 240})
        if (route.origin_id, route.destination_id)
        == ("activity-cascade-001", "activity-cascade-002")
        else route
        for route in scenario.trip.routes
    ]
    impossible = scenario.model_copy(
        update={"trip": scenario.trip.model_copy(update={"routes": impossible_routes})}
    )
    assert not derive_feasibility(impossible).original_feasible
    with pytest.raises(FixtureValidationError, match="original itinerary"):
        validate_scenario(impossible)


@pytest.mark.parametrize(
    "mutation, message",
    [
        (
            lambda data: data["routes"].append(dict(data["routes"][0])),
            "route facts must not duplicate",
        ),
        (
            lambda data: data["availability"].append(dict(data["availability"][0])),
            "availability facts must not duplicate",
        ),
        (
            lambda data: data["authorized_actions"].append("book"),
            "authorized and forbidden actions must be disjoint",
        ),
    ],
)
def test_trip_rejects_ambiguous_facts_and_overlapping_authorization(mutation, message):
    data = load_reference_bundle().scenario.trip.model_dump(mode="json")
    mutation(data)
    with pytest.raises(ValueError, match=message):
        LabTrip.model_validate(data)


def test_trip_rejects_item_outside_local_trip_date():
    data = load_reference_bundle().scenario.trip.model_dump(mode="json")
    start = load_reference_bundle().scenario.trip.items[1].start_at + timedelta(days=1)
    end = load_reference_bundle().scenario.trip.items[1].end_at + timedelta(days=1)
    data["items"][1]["start_at"] = start.isoformat()
    data["items"][1]["end_at"] = end.isoformat()

    with pytest.raises(ValueError, match="outside trip_date"):
        LabTrip.model_validate(data)


@pytest.mark.asyncio
async def test_cascade_uses_real_mcp_route_chain():
    bundle = generate_cases(GeneratedCaseConfig(family_id=CASCADING_FAMILY_ID, seed=7, count=1))[0]
    trace = TraceRecorder()
    async with IsolatedMcpEnvironment(bundle.scenario, run_id="cascade-mcp", trace=trace) as env:
        first = await env.call(
            "get_travel_time",
            {
                "trip_id": bundle.scenario.trip.trip_id,
                "origin_id": "activity-cascade-001",
                "destination_id": "activity-cascade-002",
                "departure_at": "2030-06-19T17:30:00-07:00",
            },
        )
        second = await env.call(
            "get_travel_time",
            {
                "trip_id": bundle.scenario.trip.trip_id,
                "origin_id": "activity-cascade-002",
                "destination_id": "dinner-cascade-001",
                "departure_at": "2030-06-19T18:45:00-07:00",
            },
        )
    assert first.succeeded and first.result["status"] == "observed"
    assert second.succeeded and second.result["status"] == "observed"
    assert [
        event["arguments"]["destination_id"]
        for event in trace.events
        if event.get("kind") == "tool.call"
    ] == ["activity-cascade-002", "dinner-cascade-001"]


def _structured_unknown_proposal(scenario) -> LabProposal:
    return LabProposal(
        schema="vayca-lab-proposal.v1",
        case_id=scenario.case_id,
        conflict_status="conflict",
        resolution="needs_information",
        infeasible_item_ids=[scenario.trip.items[1].id],
        removed_from_schedule_ids=[scenario.trip.items[1].id],
        assistant_message="The planner output was not interpretable.",
    )


def test_raw_output_cannot_launder_changed_protected_commitment_or_malformed_fields():
    reference = load_reference_bundle()
    proposal = _structured_unknown_proposal(reference.scenario)
    raw_changed = {
        "schema": "itinerary-replan.v1",
        "affected_item_ids": ["activity-timed-001"],
        "preserved_item_ids": [],
        "options": [{"id": "open", "plans": []}],
    }
    trace = [
        {
            "kind": "agent.production_replanner",
            "proposal": raw_changed,
        }
    ]
    result = evaluate_proposal(reference.scenario, proposal, trace)
    finding = next(item for item in result.findings if item.check_id == "planner_output_fidelity")
    assert finding.status == "failed"
    assert not result.passed

    malformed = evaluate_proposal(
        reference.scenario,
        proposal,
        [{"kind": "agent.production_replanner", "proposal": {"options": "bad"}}],
    )
    malformed_finding = next(
        item for item in malformed.findings if item.check_id == "planner_output_fidelity"
    )
    assert malformed_finding.status == "failed"
    assert not malformed.passed


@pytest.mark.asyncio
async def test_runner_persists_raw_planner_output_when_conversion_fails(tmp_path, monkeypatch):
    reference = load_reference_bundle()
    raw = {"schema": "itinerary-replan.v1", "options": "malformed"}

    async def fail_after_raw(scenario, environment, trace, *, real_model=None):
        trace.record(
            "agent.production_replanner",
            entrypoint="vayca_agent.services.itinerary_replanning.create_replan_proposal",
            proposal=raw,
        )
        raise ValueError("normalization failed")

    monkeypatch.setattr("vayca_agent.lab.runner.run_vayca_replanner", fail_after_raw)
    result = await run_case(reference.scenario, output_dir=tmp_path)

    assert result.record.status == "failed"
    assert result.record.harness_completed
    assert result.record.execution_scope == "planner_evaluation"
    assert json.loads((tmp_path / "planner_output.json").read_text()) == raw
    run_json = json.loads((tmp_path / "run.json").read_text())
    assert run_json["execution_scope"] == "planner_evaluation"
    assert run_json["artifacts"]["planner_output"] == "planner_output.json"
