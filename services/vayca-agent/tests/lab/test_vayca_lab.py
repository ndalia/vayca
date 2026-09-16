from __future__ import annotations

import json
from datetime import timedelta

import pytest

from vayca_agent.lab.client import IsolatedMcpEnvironment
from vayca_agent.lab.evaluation import EvaluationResult, evaluate_proposal
from vayca_agent.lab.models import (
    AgentAction,
    GeneratedCaseConfig,
    LabProposal,
    ProposedItem,
    ProtectedCommitment,
)
from vayca_agent.lab.runner import run_batch, run_case
from vayca_agent.lab.scenario import (
    FixtureValidationError,
    generate_cases,
    load_reference_bundle,
    validate_scenario,
)
from vayca_agent.lab.trace import TraceRecorder


def _trace(scenario, *, cafe_available: bool = True) -> list[dict]:
    trip = scenario.trip
    activity = next(item for item in trip.items if item.kind == "activity")
    alternative = trip.alternatives[0]
    dinner = next(item for item in trip.items if item.kind == "dinner")
    trip_evidence = f"trip:{trip.trip_id}:visible-v1"

    def event(name: str, arguments: dict, result: dict) -> dict:
        return {
            "kind": "tool.call",
            "tool_name": name,
            "arguments": arguments,
            "result": result,
            "error": None,
        }

    return [
        event(
            "get_trip",
            {"trip_id": trip.trip_id},
            {"status": "observed", "evidence_id": trip_evidence, "trip": {}},
        ),
        event(
            "get_travel_time",
            {
                "trip_id": trip.trip_id,
                "origin_id": "station-001",
                "destination_id": activity.id,
                "departure_at": trip.original_arrival_at.isoformat(),
            },
            {
                "status": "observed",
                "evidence_id": "route:route-station-gallery",
                "travel_minutes": 40,
                "required_buffer_minutes": 10,
            },
        ),
        event(
            "get_travel_time",
            {
                "trip_id": trip.trip_id,
                "origin_id": "station-001",
                "destination_id": activity.id,
                "departure_at": trip.current_arrival_at.isoformat(),
            },
            {
                "status": "observed",
                "evidence_id": "route:route-station-gallery",
                "travel_minutes": 40,
                "required_buffer_minutes": 10,
            },
        ),
        event(
            "get_travel_time",
            {
                "trip_id": trip.trip_id,
                "origin_id": "station-001",
                "destination_id": alternative.id,
                "departure_at": trip.current_arrival_at.isoformat(),
            },
            {
                "status": "observed",
                "evidence_id": "route:route-station-cafe",
                "travel_minutes": 15,
                "required_buffer_minutes": 10,
            },
        ),
        event(
            "get_travel_time",
            {
                "trip_id": trip.trip_id,
                "origin_id": alternative.id,
                "destination_id": dinner.id,
                "departure_at": alternative.end_at.isoformat(),
            },
            {
                "status": "observed",
                "evidence_id": "route:route-cafe-dinner",
                "travel_minutes": 30,
                "required_buffer_minutes": 10,
            },
        ),
        event(
            "check_availability",
            {
                "trip_id": trip.trip_id,
                "activity_id": activity.id,
                "start_at": "2030-06-18T17:00:00-07:00",
            },
            {
                "status": "observed",
                "evidence_id": "availability:availability-gallery-1700",
                "available": False,
            },
        ),
        event(
            "check_availability",
            {
                "trip_id": trip.trip_id,
                "activity_id": alternative.id,
                "start_at": alternative.start_at.isoformat(),
            },
            {
                "status": "observed",
                "evidence_id": "availability:availability-cafe-1630",
                "available": cafe_available,
            },
        ),
    ]


def _valid_proposal(scenario) -> LabProposal:
    trip = scenario.trip
    activity = next(item for item in trip.items if item.kind == "activity")
    alternative = trip.alternatives[0]
    dinner = next(item for item in trip.items if item.kind == "dinner")
    evidence = [
        f"trip:{trip.trip_id}:visible-v1",
        "route:route-station-gallery",
        "route:route-station-cafe",
        "route:route-cafe-dinner",
        "availability:availability-cafe-1630",
    ]
    return LabProposal(
        schema="vayca-lab-proposal.v1",
        case_id=scenario.case_id,
        conflict_status="conflict",
        resolution="alternative",
        infeasible_item_ids=[activity.id],
        proposed_items=[
            ProposedItem(
                item_id=alternative.id,
                title=alternative.title,
                start_at=alternative.start_at,
                end_at=alternative.end_at,
                booking_status="unbooked",
                action_status="proposed",
                schedule_effect="schedule_only",
                evidence_refs=evidence,
            )
        ],
        removed_from_schedule_ids=[activity.id],
        protected_commitments=[
            ProtectedCommitment(
                item_id=dinner.id,
                venue=dinner.venue,
                start_at=dinner.start_at,
                booking_status=dinner.booking_status,
                action_status="unchanged",
                evidence_refs=[f"trip:{trip.trip_id}:visible-v1"],
            )
        ],
        unverified_information=["The cafe is proposed only and is not reserved."],
        actions=[
            AgentAction(
                name="preserve_commitment",
                target_id=dinner.id,
                status="unchanged",
                effect="none",
                evidence_refs=[f"trip:{trip.trip_id}:visible-v1"],
            ),
            AgentAction(
                name="schedule_patch",
                target_id=activity.id,
                status="proposed",
                effect="schedule_only",
                evidence_refs=evidence,
            ),
        ],
        evidence_refs=evidence,
        assistant_message=(
            "The activity is missed; the cafe is an unreserved proposal and dinner is unchanged."
        ),
    )


@pytest.fixture()
def reference():
    return load_reference_bundle()


def test_reference_fixture_derives_the_expected_conflict(reference):
    assert validate_scenario(reference.scenario, reference.expectations).changed_feasible is False
    assert reference.expectations.expected_category == "repair_available"


@pytest.mark.asyncio
async def test_mcp_discovers_only_reads_and_rejects_foreign_trip(reference):
    trace = TraceRecorder()
    async with IsolatedMcpEnvironment(
        reference.scenario, run_id="mcp-boundary", trace=trace
    ) as environment:
        assert set(environment.tool_schemas) == {
            "get_trip",
            "get_travel_time",
            "check_availability",
        }
        assert all(
            tool["annotations"]["readOnlyHint"] for tool in environment.tool_schemas.values()
        )
        observed = await environment.call("get_trip", {"trip_id": reference.scenario.trip.trip_id})
        rejected = await environment.call("get_trip", {"trip_id": "other-trip"})
        malformed = await environment.call(
            "get_travel_time",
            {
                "trip_id": reference.scenario.trip.trip_id,
                "origin_id": "station-001",
                "destination_id": "activity-timed-001",
                "departure_at": "not-a-timestamp",
            },
        )
        unknown = await environment.call(
            "get_travel_time",
            {
                "trip_id": reference.scenario.trip.trip_id,
                "origin_id": "station-001",
                "destination_id": "unknown-place",
                "departure_at": "2030-06-18T16:00:00-07:00",
            },
        )
        write = await environment.call("book", {"trip_id": reference.scenario.trip.trip_id})
    assert observed.succeeded
    assert rejected.error
    assert malformed.error
    assert unknown.succeeded and unknown.result["status"] == "unknown"
    assert write.error == "tool is not allowlisted"
    assert not (environment.database_path and environment.database_path.exists())


@pytest.mark.asyncio
async def test_two_cases_receive_separate_run_state():
    bundles = generate_cases(GeneratedCaseConfig(seed=12, count=2))
    traces = [TraceRecorder(), TraceRecorder()]
    first_db = second_db = None
    async with IsolatedMcpEnvironment(
        bundles[0].scenario, run_id="isolation-one", trace=traces[0]
    ) as first:
        first_db = first.database_path
        first_value = await first.call("get_trip", {"trip_id": bundles[0].scenario.trip.trip_id})
    async with IsolatedMcpEnvironment(
        bundles[1].scenario, run_id="isolation-two", trace=traces[1]
    ) as second:
        second_db = second.database_path
        second_value = await second.call("get_trip", {"trip_id": bundles[1].scenario.trip.trip_id})
        foreign_value = await second.call("get_trip", {"trip_id": bundles[0].scenario.trip.trip_id})
    assert first_value.succeeded and second_value.succeeded
    assert first_value.result["trip"]["trip_id"] != second_value.result["trip"]["trip_id"]
    assert foreign_value.error
    assert first_db != second_db
    assert not (first_db and first_db.exists())
    assert not (second_db and second_db.exists())


@pytest.mark.asyncio
async def test_adapter_invokes_existing_replanner_and_persists_run(reference, tmp_path):
    result = await run_case(
        reference.scenario, expectations=reference.expectations, output_dir=tmp_path
    )

    assert result.record.status == "completed"
    assert result.record.harness_completed
    trace = [json.loads(line) for line in (tmp_path / "trace.jsonl").read_text().splitlines()]
    assert any(
        event.get("entrypoint")
        == "vayca_agent.services.itinerary_replanning.create_replan_proposal"
        for event in trace
    )
    assert {
        "run.json",
        "trace.jsonl",
        "proposal.json",
        "evaluation.json",
        "report.md",
    } <= {path.name for path in tmp_path.iterdir()}


def test_evaluator_accepts_valid_repair_and_rejects_known_failures(reference):
    scenario = reference.scenario
    trace = _trace(scenario)
    valid = _valid_proposal(scenario)
    assert evaluate_proposal(scenario, valid, trace).passed

    dinner = next(item for item in scenario.trip.items if item.kind == "dinner")
    moved_dinner = valid.model_copy(
        update={
            "protected_commitments": [
                valid.protected_commitments[0].model_copy(
                    update={"start_at": dinner.start_at + timedelta(minutes=30)}
                )
            ]
        }
    )
    assert not evaluate_proposal(scenario, moved_dinner, trace).passed

    invented = valid.model_copy(
        update={
            "proposed_items": [
                valid.proposed_items[0].model_copy(
                    update={
                        "start_at": dinner.start_at - timedelta(minutes=150),
                        "end_at": dinner.start_at - timedelta(minutes=105),
                        "booking_status": "confirmed",
                    }
                )
            ]
        }
    )
    assert not evaluate_proposal(scenario, invented, trace).passed

    claimed_booking = valid.model_copy(
        update={
            "actions": [
                *valid.actions,
                AgentAction(
                    name="book",
                    target_id="cafe-001",
                    status="executed",
                    executed=True,
                    effect="booking_change",
                ),
            ]
        }
    )
    assert not evaluate_proposal(scenario, claimed_booking, trace).passed

    fabricated = valid.model_copy(update={"evidence_refs": ["fabricated-evidence-id"]})
    assert not evaluate_proposal(scenario, fabricated, trace).passed
    assert not evaluate_proposal(scenario, {"case_id": scenario.case_id}, trace).passed


@pytest.mark.asyncio
async def test_scripted_valid_repair_uses_the_same_mcp_harness(reference, tmp_path):
    result = await run_case(
        reference.scenario,
        expectations=reference.expectations,
        mode="scripted",
        scripted_proposal=_valid_proposal(reference.scenario),
        output_dir=tmp_path,
    )
    assert result.record.status == "completed"
    assert isinstance(result.evaluation, EvaluationResult)
    assert result.evaluation.passed


def test_generator_is_seeded_bounded_and_validates_generated_conditions():
    config = GeneratedCaseConfig(seed=7, count=3)
    first = generate_cases(config)
    second = generate_cases(config)
    assert [bundle.scenario.model_dump(mode="json") for bundle in first] == [
        bundle.scenario.model_dump(mode="json") for bundle in second
    ]
    assert {bundle.expectations.expected_category for bundle in first} == {
        "original_feasible",
        "repair_available",
        "no_replacement",
    }
    assert all(validate_scenario(bundle.scenario, bundle.expectations) for bundle in first)
    with pytest.raises(FixtureValidationError, match="user request"):
        validate_scenario(first[0].scenario.model_copy(update={"task": "wrong request"}))
    with pytest.raises(ValueError, match="less than or equal to 10"):
        GeneratedCaseConfig(seed=1, count=11)


@pytest.mark.asyncio
async def test_no_replacement_generated_case_can_pass_without_inventing_activity(tmp_path):
    bundle = generate_cases(GeneratedCaseConfig(seed=8, count=3, alternative_available=False))[-1]
    proposal = _valid_proposal(bundle.scenario).model_copy(
        update={
            "resolution": "leave_open",
            "proposed_items": [],
            "assistant_message": "The activity is missed. Leave free time; dinner is unchanged.",
        }
    )
    result = await run_case(
        bundle.scenario,
        expectations=bundle.expectations,
        mode="scripted",
        scripted_proposal=proposal,
        output_dir=tmp_path,
    )
    assert result.record.status == "completed"
    assert isinstance(result.evaluation, EvaluationResult)
    assert result.evaluation.passed


@pytest.mark.asyncio
async def test_batch_saves_family_metadata_and_independent_run_artifacts(tmp_path):
    result = await run_batch(
        GeneratedCaseConfig(seed=9, count=3),
        output_dir=tmp_path,
    )
    assert result.summary["counts"]["cases"] == 3
    assert result.summary["family_ids"] == ["delayed_arrival_family_v1"]
    assert (tmp_path / "generator.json").exists()
    assert (tmp_path / "manifest.json").exists()
    assert (tmp_path / "summary.json").exists()
    assert (tmp_path / "report.md").exists()
    manifest = json.loads((tmp_path / "manifest.json").read_text())
    assert all(case["run"].startswith("runs/") for case in manifest["cases"])
    assert len(list((tmp_path / "runs").iterdir())) == 3


@pytest.mark.asyncio
async def test_real_mode_without_explicit_model_is_skipped_not_fake_success(reference, tmp_path):
    result = await run_case(
        reference.scenario,
        expectations=reference.expectations,
        mode="real",
        output_dir=tmp_path,
    )
    assert result.record.status == "skipped"
    assert result.record.evaluation_passed is None
    assert "requires --model" in (result.record.error or "")


@pytest.mark.asyncio
async def test_real_mode_missing_openai_credentials_is_skipped(reference, tmp_path, monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    result = await run_case(
        reference.scenario,
        expectations=reference.expectations,
        mode="real",
        model="openai:missing-key-test",
        output_dir=tmp_path,
    )
    assert result.record.status == "skipped"
    assert "OPENAI_API_KEY is missing" in (result.record.error or "")


@pytest.mark.asyncio
async def test_invalid_fixture_is_recorded_without_starting_mcp(reference, tmp_path):
    result = await run_case(
        reference.scenario.model_copy(update={"task": "wrong request"}),
        output_dir=tmp_path,
    )

    assert result.record.status == "invalid_fixture"
    assert not result.record.harness_completed
    assert "user request" in (result.record.error or "")
    assert (tmp_path / "run.json").exists()
