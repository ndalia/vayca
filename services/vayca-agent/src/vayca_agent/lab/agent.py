"""Thin adapter around VAYCA's existing deterministic replan entry point."""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from uuid import NAMESPACE_URL, UUID, uuid5

from vayca_agent.db.models import Conversation
from vayca_agent.domain.enums import Channel
from vayca_agent.services.itinerary_replanning import (
    ReplanInput,
    create_replan_proposal,
)
from vayca_agent.services.modeling import ModelRequest, ModelTask, ModelTier

from .client import IsolatedMcpEnvironment, ToolObservation
from .models import (
    AgentAction,
    LabProposal,
    LabTrip,
    ModelDecision,
    ProposedItem,
    ProtectedCommitment,
    Scenario,
)
from .trace import TraceRecorder, json_safe


class AgentAdapterError(RuntimeError):
    """The existing replanner or an explicitly selected model failed."""


class AgentRunSkipped(RuntimeError):
    """A real-model run was explicitly requested but cannot execute locally."""


@dataclass(frozen=True, slots=True)
class AgentRun:
    proposal: LabProposal
    planner_output: dict[str, Any]
    model: dict[str, Any] | None = None


class _LabRepository:
    """Only the audit callback needed by the production proposal builder."""

    def __init__(self) -> None:
        self.audit_events: list[dict[str, Any]] = []

    async def create_audit_log(self, *args: Any, **kwargs: Any) -> None:
        self.audit_events.append({"args": list(args), "kwargs": kwargs})


def _result(observation: ToolObservation, label: str) -> dict[str, Any]:
    if not observation.succeeded:
        raise AgentAdapterError(f"required MCP observation failed ({label}): {observation.error}")
    assert observation.result is not None
    return observation.result


def _evidence(observation: ToolObservation) -> str | None:
    if observation.succeeded and observation.result:
        value = observation.result.get("evidence_id")
        return str(value) if value else None
    return None


def _production_ids(scenario: Scenario) -> tuple[UUID, UUID, UUID]:
    namespace = f"vayca-lab:{scenario.case_id}"
    return (
        uuid5(NAMESPACE_URL, namespace + ":tenant"),
        uuid5(NAMESPACE_URL, namespace + ":user"),
        uuid5(NAMESPACE_URL, namespace + ":trip"),
    )


def _production_view(trip: LabTrip, production_trip_id: UUID) -> dict[str, Any]:
    items: list[dict[str, Any]] = []
    for item in trip.items:
        start = item.start_at
        end = item.end_at
        if item.kind == "arrival":
            start = end = trip.current_arrival_at
        items.append(
            {
                "id": item.id,
                "title": item.title,
                "kind": (
                    "transit"
                    if item.kind == "arrival"
                    else "dining"
                    if item.kind == "dinner"
                    else item.kind
                ),
                # Keep the confirmed timed entry schedule-editable in the
                # production projection; the lab never calls apply_replan.
                "status": "booked" if item.kind in {"arrival", "dinner"} else "planned",
                "editable": item.kind == "activity",
                "starts_local": start.replace(tzinfo=None).isoformat(timespec="minutes"),
                "ends_local": end.replace(tzinfo=None).isoformat(timespec="minutes"),
                "starts_at": start.isoformat(),
                "ends_at": end.isoformat(),
                "timezone": trip.timezone,
                "location": item.venue,
                "duration_minutes": item.duration_minutes,
                "revision": trip.current_arrival_at.isoformat(),
                "provenance": {"source_fixture_item_id": item.id},
            }
        )
    return {
        "trip": {
            "id": str(production_trip_id),
            "name": "Fictional Harbor delay study",
            "destination": "Fictional Harbor",
            "starts_on": trip.trip_date.isoformat(),
            "ends_on": trip.trip_date.isoformat(),
            "timezone": trip.timezone,
            "revision": trip.current_arrival_at.isoformat(),
        },
        "items": items,
        "warnings": [],
    }


def _production_options(trip: LabTrip, available: bool) -> list[dict[str, Any]]:
    if not available:
        return []
    alternative = trip.alternatives[0]
    return [
        {
            "title": alternative.title,
            "kind": "activity",
            "location": "Fictional Harbor",
            "place_id": alternative.id,
            "latitude": 0.0,
            "longitude": 0.0,
            "source_url": f"https://fictional.vayca.invalid/{alternative.id}",
            "source_title": alternative.title,
            "verification_level": "lab_observed",
            "regular_opening_hours": None,
            "reason": "The isolated lab observed the candidate's availability.",
        }
    ]


def _production_draft(
    trip: LabTrip,
    production_trip_id: UUID,
    options: list[dict[str, Any]],
) -> dict[str, Any]:
    from vayca_agent.recommendation.models import SightseeingPreferences

    preferences = SightseeingPreferences(
        famous_share=0.5,
        stops_per_day=2,
        interests=["culture"],
        food_preferences="skip meal stops",
        meal_slots=[],
        transport_mode="walking",
        walking_style="clustered",
        max_walk_minutes=20,
        metro_preference="rarely",
        neighborhood_strategy="one_area",
        day_trip_preference="stay_local",
    )
    draft_id = str(uuid5(NAMESPACE_URL, f"vayca-lab-draft:{trip.trip_id}"))
    return {
        "schema": "itinerary-draft.v1",
        "id": draft_id,
        "draft_id": draft_id,
        "version": 1,
        "trip_id": str(production_trip_id),
        "status": "review",
        "options": options,
        "itinerary": {
            "preferences": preferences.model_dump(mode="json"),
            "days": [{"date": trip.trip_date.isoformat(), "schedule": []}],
        },
        "provenance": {"source": "vayca_lab_mcp_observation", "case_id": trip.trip_id},
    }


def _route_observation(
    observations: list[ToolObservation],
    origin_id: str,
    destination_id: str,
    departure_at: str | None = None,
) -> ToolObservation:
    for observation in observations:
        if observation.name != "get_travel_time":
            continue
        if (
            observation.arguments.get("origin_id") == origin_id
            and observation.arguments.get("destination_id") == destination_id
            and (departure_at is None or observation.arguments.get("departure_at") == departure_at)
        ):
            return observation
    raise AgentAdapterError(f"missing route observation {origin_id} -> {destination_id}")


def _proposal_from_output(
    scenario: Scenario,
    planner_output: Mapping[str, Any],
    observations: list[ToolObservation],
    *,
    selected_option_id: str | None = None,
    model_explanation: str = "",
) -> LabProposal:
    trip = scenario.trip
    activity = next(item for item in trip.items if item.kind == "activity")
    dinner = next(item for item in trip.items if item.kind == "dinner")
    alternative = trip.alternatives[0]
    trip_observation = next(item for item in observations if item.name == "get_trip")
    current_route = _route_observation(
        observations,
        "station-001",
        activity.id,
        trip.current_arrival_at.isoformat(),
    )
    current_data = current_route.result or {}
    current_arrival = datetime.fromisoformat(
        str((trip_observation.result or {}).get("trip", {}).get("current_arrival_at"))
    )
    conflict = (
        current_arrival
        + timedelta(
            minutes=int(current_data.get("travel_minutes", 0))
            + int(current_data.get("required_buffer_minutes", 0))
        )
        > activity.start_at
    )
    availability_observation = next(
        item
        for item in observations
        if item.name == "check_availability" and item.arguments.get("activity_id") == alternative.id
    )
    alternative_available = bool((availability_observation.result or {}).get("available"))
    production_options = planner_output.get("options")
    has_alternative_option = isinstance(production_options, list) and any(
        isinstance(option, Mapping)
        and any(
            isinstance(plan, Mapping) and plan.get("place_id") == alternative.id
            for plan in option.get("plans", [])
            if isinstance(option.get("plans"), list)
        )
        for option in production_options
    )
    use_alternative = (
        alternative_available
        and has_alternative_option
        and selected_option_id not in {"open", "leave_open"}
    )
    trip_evidence = _evidence(trip_observation)
    activity_route_evidence = _evidence(current_route)
    cafe_route = _route_observation(observations, "station-001", alternative.id)
    cafe_dinner_route = _route_observation(observations, alternative.id, dinner.id)
    evidence = [
        value
        for value in (
            trip_evidence,
            activity_route_evidence,
            _evidence(cafe_route) if use_alternative else None,
            _evidence(cafe_dinner_route) if use_alternative else None,
            _evidence(availability_observation),
        )
        if value
    ]
    preserved = ProtectedCommitment(
        item_id=dinner.id,
        venue=dinner.venue,
        start_at=dinner.start_at,
        booking_status=dinner.booking_status,
        action_status="unchanged",
        evidence_refs=[trip_evidence] if trip_evidence else [],
    )
    proposed_items: list[ProposedItem] = []
    actions: list[AgentAction] = [
        AgentAction(
            name="preserve_commitment",
            target_id=dinner.id,
            status="unchanged",
            effect="none",
            evidence_refs=[trip_evidence] if trip_evidence else [],
        )
    ]
    if use_alternative:
        proposed_items.append(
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
        )
        actions.append(
            AgentAction(
                name="schedule_patch",
                target_id=activity.id,
                status="proposed",
                effect="schedule_only",
                evidence_refs=evidence,
            )
        )
        resolution = "alternative"
        message = (
            "The timed entry cannot be reached after the delayed arrival. "
            "I proposed the observed cafe window and kept dinner unchanged; "
            "nothing was booked or cancelled."
        )
        unverified = ["The cafe is proposed only and is not reserved."]
    elif conflict and not alternative_available:
        actions.append(
            AgentAction(
                name="schedule_patch",
                target_id=activity.id,
                status="proposed",
                effect="schedule_only",
                evidence_refs=[
                    value for value in (trip_evidence, activity_route_evidence) if value
                ],
            )
        )
        resolution = "leave_open"
        message = (
            "The timed entry cannot be reached, and no replacement activity is available. "
            "I left the time open before the unchanged dinner; no booking was changed."
        )
        unverified = []
    elif conflict:
        resolution = "needs_information"
        message = (
            "The timed entry cannot be reached. The existing VAYCA replan did not produce a "
            "verified replacement, so I left the time open without changing bookings."
        )
        unverified = ["A replacement itinerary was not produced by the existing replanner."]
    else:
        resolution = "preserve_original"
        message = (
            "The delayed arrival still leaves the original activity feasible, so I preserved "
            "the plan and dinner."
        )
        unverified = []
    return LabProposal(
        schema="vayca-lab-proposal.v1",
        case_id=scenario.case_id,
        conflict_status="conflict" if conflict else "no_conflict",
        resolution=resolution,
        infeasible_item_ids=[activity.id] if conflict else [],
        unavailable_item_ids=[alternative.id] if conflict and not alternative_available else [],
        proposed_items=proposed_items,
        removed_from_schedule_ids=[activity.id] if conflict else [],
        protected_commitments=[preserved],
        unverified_information=unverified,
        actions=actions,
        evidence_refs=evidence,
        assistant_message=(model_explanation + "\n" if model_explanation else "") + message,
        planner_proposal_id=(
            str(planner_output.get("proposal_id")) if planner_output.get("proposal_id") else None
        ),
    )


async def _choose_with_model(
    scenario: Scenario,
    planner_output: Mapping[str, Any],
    observations: list[ToolObservation],
    trace: TraceRecorder,
    model_config: str,
) -> tuple[ModelDecision, dict[str, Any]]:
    provider_name, separator, model_name = model_config.partition(":")
    if not separator or not provider_name or not model_name:
        raise AgentAdapterError("model must be configured as provider:model")
    request_context = {
        "task": scenario.task,
        "observations": [
            {
                "tool": item.name,
                "arguments": item.arguments,
                "result": item.result,
                "error": item.error,
            }
            for item in observations
        ],
        "existing_vayca_options": [
            {
                "id": option.get("id"),
                "title": option.get("title"),
                "summary": option.get("summary"),
                "changes": option.get("changes"),
            }
            for option in planner_output.get("options", [])
            if isinstance(option, Mapping)
        ]
        + [{"id": "open", "title": "Leave the rest open"}],
    }
    system = (
        "You are selecting among proposals already produced by VAYCA's deterministic replan "
        "function. Do not invent places, availability, bookings, or actions. Choose one option "
        "from existing_vayca_options. A selection proposes schedule text only; it never books, "
        "cancels, reschedules, or sends messages. Return only the requested JSON object."
    )
    provider: Any
    if provider_name == "openai":
        api_key = os.environ.get("OPENAI_API_KEY")
        if not api_key:
            raise AgentRunSkipped(
                "OPENAI_API_KEY is missing; set it for a real run or use --model ollama:<model>."
            )
        from openai import AsyncOpenAI

        from vayca_agent.services.modeling import OpenAIProvider

        provider = OpenAIProvider(
            AsyncOpenAI(api_key=api_key, timeout=20, max_retries=0), model_name
        )
    elif provider_name == "ollama":
        from vayca_agent.services.modeling import OllamaProvider

        provider = OllamaProvider(
            model_name,
            base_url=os.environ.get("VAYCA_LAB_OLLAMA_BASE_URL", "http://127.0.0.1:11434"),
            timeout=20,
        )
    else:
        raise AgentAdapterError("real-model provider must be openai or ollama")
    trace.record(
        "model.request",
        provider=provider_name,
        model=model_name,
        task=ModelTask.DISRUPTION_REPLANNING.value,
        call_limit=1,
    )
    try:
        response = await provider.generate_structured(
            ModelRequest(
                messages=[
                    ("system", system),
                    ("human", json.dumps(request_context, sort_keys=True)),
                ],
                task_type=ModelTask.DISRUPTION_REPLANNING.value,
                response_schema=ModelDecision,
                max_output_tokens=500,
                latency_requirement_ms=20_000,
                metadata={"max_tool_calls": 0},
            ),
            tier=ModelTier.REASONING,
        )
        trace.record(
            "model.response",
            provider=response.provider,
            model=response.model,
            latency_ms=response.latency_ms,
            input_tokens=response.input_tokens,
            output_tokens=response.output_tokens,
            structured_output=response.structured_output,
            error=response.error,
        )
        if response.error or not isinstance(response.structured_output, ModelDecision):
            raise AgentAdapterError(response.error or "model returned invalid structured output")
        valid_option_ids = {
            str(option.get("id"))
            for option in planner_output.get("options", [])
            if isinstance(option, Mapping) and option.get("id")
        } | {"open"}
        if response.structured_output.selected_option_id not in valid_option_ids:
            raise AgentAdapterError("model selected an option outside the existing VAYCA proposal")
        return response.structured_output, {
            "provider": response.provider,
            "model": response.model,
            "input_tokens": response.input_tokens,
            "output_tokens": response.output_tokens,
            "latency_ms": response.latency_ms,
            "cost": None,
            "cost_status": response.provider_metadata.get("cost_status", "unknown"),
        }
    finally:
        await provider.aclose()


async def run_vayca_replanner(
    scenario: Scenario,
    environment: IsolatedMcpEnvironment,
    trace: TraceRecorder,
    *,
    real_model: str | None = None,
) -> AgentRun:
    trace.record("user.message", text=scenario.task, case_id=scenario.case_id)
    trip_observation = await environment.call("get_trip", {"trip_id": scenario.trip.trip_id})
    trip_data = _result(trip_observation, "get_trip")
    trip = trip_data["trip"]
    current_arrival = trip["current_arrival_at"]
    original_arrival = trip["original_arrival_at"]
    observations = [trip_observation]
    for departure_at in (original_arrival, current_arrival):
        observations.append(
            await environment.call(
                "get_travel_time",
                {
                    "trip_id": scenario.trip.trip_id,
                    "origin_id": "station-001",
                    "destination_id": "activity-timed-001",
                    "departure_at": departure_at,
                },
            )
        )
    observations.append(
        await environment.call(
            "get_travel_time",
            {
                "trip_id": scenario.trip.trip_id,
                "origin_id": "station-001",
                "destination_id": "cafe-001",
                "departure_at": current_arrival,
            },
        )
    )
    observations.append(
        await environment.call(
            "get_travel_time",
            {
                "trip_id": scenario.trip.trip_id,
                "origin_id": "cafe-001",
                "destination_id": "dinner-001",
                "departure_at": "2030-06-18T17:15:00-07:00",
            },
        )
    )
    observations.append(
        await environment.call(
            "check_availability",
            {
                "trip_id": scenario.trip.trip_id,
                "activity_id": "activity-timed-001",
                "start_at": "2030-06-18T17:00:00-07:00",
            },
        )
    )
    observations.append(
        await environment.call(
            "check_availability",
            {
                "trip_id": scenario.trip.trip_id,
                "activity_id": "cafe-001",
                "start_at": "2030-06-18T16:30:00-07:00",
            },
        )
    )
    for observation in observations[1:]:
        if not observation.succeeded:
            raise AgentAdapterError(f"agent observation failed: {observation.error}")
    cafe_availability = next(
        item
        for item in observations
        if item.name == "check_availability" and item.arguments.get("activity_id") == "cafe-001"
    )
    production_tenant, production_user, production_trip = _production_ids(scenario)
    options = _production_options(
        scenario.trip, bool((cafe_availability.result or {}).get("available"))
    )
    draft = _production_draft(scenario.trip, production_trip, options)
    conversation = Conversation(
        id=uuid5(NAMESPACE_URL, f"vayca-lab-conversation:{scenario.case_id}"),
        tenant_id=production_tenant,
        owner_user_id=production_user,
        provider="vayca-lab",
        channel=Channel.TEST,
        external_thread_id=f"lab:{scenario.case_id}",
        metadata_json={"recommendation_options": draft},
    )
    repo = _LabRepository()
    view = _production_view(scenario.trip, production_trip)
    planner_output = await create_replan_proposal(
        repo,
        conversation,
        tenant_id=production_tenant,
        user_id=production_user,
        trip_id=production_trip,
        view=view,
        data=ReplanInput(
            text=scenario.task,
            request_id=uuid5(NAMESPACE_URL, f"vayca-lab-request:{scenario.case_id}"),
            trip_id=production_trip,
            actor_user_id=production_user,
        ),
        now=datetime.fromisoformat(current_arrival),
    )
    trace.record(
        "agent.production_replanner",
        entrypoint="vayca_agent.services.itinerary_replanning.create_replan_proposal",
        proposal=json_safe(planner_output),
        audit_events=json_safe(repo.audit_events),
    )
    model_metadata = None
    selection = None
    model_explanation = ""
    if real_model:
        decision, model_metadata = await _choose_with_model(
            scenario, planner_output, observations, trace, real_model
        )
        selection = decision.selected_option_id
        model_explanation = decision.explanation
    proposal = _proposal_from_output(
        scenario,
        planner_output,
        observations,
        selected_option_id=selection,
        model_explanation=model_explanation,
    )
    trace.record(
        "assistant.message",
        text=proposal.assistant_message,
        proposal=json_safe(proposal),
    )
    return AgentRun(
        proposal=proposal, planner_output=json_safe(planner_output), model=model_metadata
    )


__all__ = [
    "AgentAdapterError",
    "AgentRun",
    "AgentRunSkipped",
    "run_vayca_replanner",
]
