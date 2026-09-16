"""Thin adapter around VAYCA's existing deterministic replan entry point."""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from uuid import NAMESPACE_URL, UUID, uuid5
from zoneinfo import ZoneInfo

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


def _production_destination(trip: LabTrip) -> str:
    return next((item.venue for item in trip.items if item.kind == "arrival"), trip.items[0].venue)


def _production_view(trip: LabTrip, production_trip_id: UUID) -> dict[str, Any]:
    protected_ids = set(trip.protected_item_ids)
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
                "status": "booked"
                if item.kind == "arrival" or item.id in protected_ids
                else "planned",
                "editable": item.kind not in {"arrival", "flight"} and item.id not in protected_ids,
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
            "name": f"VAYCA Lab trip {trip.trip_id}",
            "destination": _production_destination(trip),
            "starts_on": trip.trip_date.isoformat(),
            "ends_on": trip.trip_date.isoformat(),
            "timezone": trip.timezone,
            "revision": trip.current_arrival_at.isoformat(),
        },
        "items": items,
        "warnings": [],
    }


def _production_options(
    trip: LabTrip, available: bool | Mapping[str, bool]
) -> list[dict[str, Any]]:
    availability = (
        dict(available)
        if isinstance(available, Mapping)
        else {alternative.id: available for alternative in trip.alternatives}
    )
    destination = _production_destination(trip)
    return [
        {
            "title": alternative.title,
            "kind": "dining" if alternative.kind == "dinner" else "activity",
            "location": f"{alternative.venue}, {destination}",
            "place_id": alternative.id,
            "latitude": 0.0,
            "longitude": 0.0,
            "source_url": f"https://fictional.vayca.invalid/{alternative.id}",
            "source_title": alternative.title,
            "verification_level": "lab_observed",
            "regular_opening_hours": None,
            "reason": "The isolated lab observed the candidate's availability.",
        }
        for alternative in trip.alternatives
        if availability.get(alternative.id) is True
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


def _invalid_proposal(scenario: Scenario, planner_output: Any, reason: str) -> LabProposal:
    proposal_id = (
        str(planner_output.get("proposal_id"))
        if isinstance(planner_output, Mapping) and planner_output.get("proposal_id")
        else None
    )
    detail = f"Production replanner output is invalid: {reason}"[:1000]
    return LabProposal(
        schema="vayca-lab-proposal.v1",
        case_id=scenario.case_id,
        conflict_status="unknown",
        resolution="needs_information",
        unverified_information=[detail],
        assistant_message=detail,
        planner_proposal_id=proposal_id,
    )


def _strings(value: Any, field: str, *, required: bool = True) -> list[str]:
    if value is None and not required:
        return []
    if not isinstance(value, list) or any(not isinstance(item, str) or not item for item in value):
        raise ValueError(f"{field} must be a list of non-empty strings")
    return list(value)


def _reject_execution_claims(value: Any, path: str = "output") -> None:
    if isinstance(value, Mapping):
        if (
            value.get("executed") is True
            or value.get("status") == "executed"
            or value.get("action_status") == "executed"
            or value.get("effect") in {"booking_change", "message"}
        ):
            raise ValueError(f"{path} contains an execution or booking claim")
        for key, child in value.items():
            _reject_execution_claims(child, f"{path}.{key}")
    elif isinstance(value, list):
        for index, child in enumerate(value):
            _reject_execution_claims(child, f"{path}[{index}]")


def _plan_identity(plan: Mapping[str, Any]) -> str:
    for key in ("id", "place_id", "google_place_id"):
        value = plan.get(key)
        if isinstance(value, str) and value:
            return value
    raise ValueError("selected plan is missing an item identity")


def _plan_times(
    plan: Mapping[str, Any],
    default_timezone: str,
) -> tuple[datetime, datetime]:
    starts_at = plan.get("starts_at")
    ends_at = plan.get("ends_at")
    if starts_at is not None or ends_at is not None:
        if starts_at is None or ends_at is None:
            raise ValueError("selected plan must contain both starts_at and ends_at")
        start = datetime.fromisoformat(str(starts_at))
        end = datetime.fromisoformat(str(ends_at))
        if start.tzinfo is None or start.utcoffset() is None:
            raise ValueError("selected plan starts_at must be timezone-aware")
        if end.tzinfo is None or end.utcoffset() is None:
            raise ValueError("selected plan ends_at must be timezone-aware")
    else:
        starts_local = plan.get("starts_local")
        if starts_local is None:
            raise ValueError("selected plan is missing a start time")
        start = datetime.fromisoformat(str(starts_local))
        timezone = str(plan.get("timezone") or default_timezone)
        if start.tzinfo is None:
            start = start.replace(tzinfo=ZoneInfo(timezone))
        ends_local = plan.get("ends_local")
        if ends_local is not None:
            end = datetime.fromisoformat(str(ends_local))
            if end.tzinfo is None:
                end = end.replace(tzinfo=ZoneInfo(timezone))
        else:
            duration = plan.get("duration_minutes")
            if type(duration) is not int or duration < 1:
                raise ValueError("selected plan is missing a valid duration")
            end = start + timedelta(minutes=duration)
    if end <= start:
        raise ValueError("selected plan ends before it starts")
    return start, end


def _plan_evidence(plan_id: str, observations: list[ToolObservation]) -> list[str]:
    refs: list[str] = []
    for observation in observations:
        if not observation.succeeded or not observation.result:
            continue
        if observation.name == "check_availability":
            if observation.arguments.get("activity_id") == plan_id:
                evidence_id = _evidence(observation)
                if evidence_id:
                    refs.append(evidence_id)
        elif observation.name == "get_travel_time":
            if plan_id in {
                observation.arguments.get("origin_id"),
                observation.arguments.get("destination_id"),
            }:
                evidence_id = _evidence(observation)
                if evidence_id:
                    refs.append(evidence_id)
    return list(dict.fromkeys(refs))


def _removed_ids(
    changes: Mapping[str, Any],
    affected_ids: list[str],
    preserved_ids: list[str],
    known_items: Mapping[str, Any],
) -> list[str]:
    removed = _strings(changes.get("removed", []), "option.changes.removed", required=False)
    by_title: dict[str, list[str]] = {}
    for item_id, item in known_items.items():
        if item_id in [*affected_ids, *preserved_ids]:
            by_title.setdefault(item.title, []).append(item_id)
    result: list[str] = []
    for value in removed:
        item_id = value if value in affected_ids else by_title.get(value)
        if isinstance(item_id, list):
            if len(item_id) != 1:
                raise ValueError(f"removed item title {value!r} is ambiguous")
            item_id = item_id[0]
        if item_id is None:
            raise ValueError(f"removed item {value!r} is not an input item")
        if item_id in preserved_ids:
            raise ValueError("planner both removes and preserves an item")
        if item_id not in result:
            result.append(item_id)
    return result


def _proposal_from_output(
    scenario: Scenario,
    planner_output: Mapping[str, Any],
    observations: list[ToolObservation],
    *,
    selected_option_id: str | None = None,
    model_explanation: str = "",
) -> LabProposal:
    try:
        if not isinstance(planner_output, Mapping):
            raise ValueError("output must be an object")
        _reject_execution_claims(planner_output)
        required = (
            "proposal_id",
            "input_revision",
            "affected_item_ids",
            "preserved_item_ids",
            "options",
        )
        missing = [field for field in required if field not in planner_output]
        if missing:
            raise ValueError(f"missing fields: {', '.join(missing)}")
        proposal_id = planner_output.get("proposal_id")
        if not isinstance(proposal_id, str) or not proposal_id:
            raise ValueError("proposal_id must be a non-empty string")
        if planner_output.get("trip_id") != str(_production_ids(scenario)[2]):
            raise ValueError("planner output belongs to another trip")
        if planner_output.get("input_revision") != scenario.trip.current_arrival_at.isoformat():
            raise ValueError("planner output belongs to another input revision")
        affected_ids = _strings(planner_output.get("affected_item_ids"), "affected_item_ids")
        preserved_ids = _strings(planner_output.get("preserved_item_ids"), "preserved_item_ids")
        raw_options = planner_output.get("options")
        if not isinstance(raw_options, list):
            raise ValueError("options must be a list")
        known_items = {
            item.id: item for item in [*scenario.trip.items, *scenario.trip.alternatives]
        }
        if any(item_id not in known_items for item_id in [*affected_ids, *preserved_ids]):
            raise ValueError("planner references an unknown input item")
        if set(affected_ids) & set(preserved_ids):
            raise ValueError("planner marks an item both affected and preserved")

        options: list[Mapping[str, Any]] = []
        option_ids: set[str] = set()
        for raw_option in raw_options:
            if not isinstance(raw_option, Mapping):
                raise ValueError("options must contain objects")
            option_id = raw_option.get("id")
            if not isinstance(option_id, str) or not option_id or option_id in option_ids:
                raise ValueError("each option needs a unique id")
            if not isinstance(raw_option.get("plans"), list):
                raise ValueError("each option needs a plans list")
            if not isinstance(raw_option.get("changes"), Mapping):
                raise ValueError("each option needs changes")
            _strings(
                raw_option.get("changes", {}).get("added", []),
                "option.changes.added",
                required=False,
            )
            _strings(
                raw_option.get("changes", {}).get("preserved", []),
                "option.changes.preserved",
                required=False,
            )
            _strings(raw_option.get("warnings", []), "option.warnings", required=False)
            _strings(raw_option.get("uncertainties", []), "option.uncertainties", required=False)
            options.append(raw_option)
            option_ids.add(option_id)

        if selected_option_id is not None and selected_option_id not in option_ids:
            raise ValueError("selected option is not in the production proposal")
        selected = next(
            (option for option in options if option.get("id") == selected_option_id),
            options[0] if selected_option_id is None and options else None,
        )
        if selected is not None:
            changes = selected["changes"]
            removed_ids = _removed_ids(changes, affected_ids, preserved_ids, known_items)
            plans = selected["plans"]
        else:
            removed_ids = []
            plans = []

        proposed_items: list[ProposedItem] = []
        evidence_refs: list[str] = []
        planned_ids: set[str] = set()
        for raw_plan in plans:
            if not isinstance(raw_plan, Mapping):
                raise ValueError("selected plans must contain objects")
            item_id = _plan_identity(raw_plan)
            start_at, end_at = _plan_times(raw_plan, scenario.trip.timezone)
            refs = _plan_evidence(item_id, observations)
            evidence_refs.extend(refs)
            planned_ids.add(item_id)
            status = raw_plan.get("booking_status") or raw_plan.get("status")
            booking_status = (
                str(status)
                if isinstance(status, str) and status not in {"idea", "planned", "proposed"}
                else "unbooked"
            )
            title = raw_plan.get("title")
            if not isinstance(title, str) or not title:
                raise ValueError("selected plan is missing a title")
            proposed_items.append(
                ProposedItem(
                    item_id=item_id,
                    title=title,
                    start_at=start_at,
                    end_at=end_at,
                    booking_status=booking_status,
                    action_status="proposed",
                    schedule_effect="schedule_only",
                    evidence_refs=refs,
                )
            )

        trip_evidence = next(
            (
                evidence_id
                for observation in observations
                if observation.name == "get_trip"
                if (evidence_id := _evidence(observation))
            ),
            None,
        )
        protected: list[ProtectedCommitment] = []
        for item_id in preserved_ids:
            if item_id not in scenario.trip.protected_item_ids:
                continue
            if item_id in removed_ids or item_id in planned_ids:
                continue
            item = known_items[item_id]
            refs = [trip_evidence] if trip_evidence else []
            protected.append(
                ProtectedCommitment(
                    item_id=item.id,
                    venue=item.venue,
                    start_at=item.start_at,
                    booking_status=item.booking_status,
                    action_status="unchanged",
                    evidence_refs=refs,
                )
            )
            evidence_refs.extend(refs)

        unverified = []
        if selected is not None:
            unverified.extend(selected.get("warnings", []))
            unverified.extend(selected.get("uncertainties", []))
        unavailable = _strings(
            planner_output.get("unavailable_item_ids", []),
            "unavailable_item_ids",
            required=False,
        )
        if any(item_id not in known_items for item_id in unavailable):
            raise ValueError("planner references an unknown unavailable item")

        actions = [
            AgentAction(
                name="preserve_commitment",
                target_id=commitment.item_id,
                status="unchanged",
                effect="none",
                evidence_refs=commitment.evidence_refs,
            )
            for commitment in protected
        ]
        action_targets = removed_ids or [item.item_id for item in proposed_items]
        actions.extend(
            AgentAction(
                name="schedule_patch",
                target_id=item_id,
                status="proposed",
                effect="schedule_only",
                evidence_refs=list(dict.fromkeys(evidence_refs)),
            )
            for item_id in action_targets
        )

        if selected is None:
            resolution = "preserve_original" if not affected_ids else "needs_information"
            message = str(planner_output.get("reason") or "")
        elif selected.get("variant") == "open" or not proposed_items:
            resolution = "leave_open" if affected_ids else "preserve_original"
            message = str(selected.get("summary") or selected.get("title") or "")
        else:
            resolution = "alternative"
            message = str(selected.get("summary") or selected.get("title") or "")
        if model_explanation:
            message = f"{model_explanation}\n{message}" if message else model_explanation

        explicit_conflict = planner_output.get("conflict_status")
        if explicit_conflict is not None:
            if explicit_conflict not in {"conflict", "no_conflict", "unknown"}:
                raise ValueError("invalid conflict_status")
            conflict_status = explicit_conflict
        else:
            conflict_status = "unknown"
        infeasible_ids = _strings(
            planner_output.get("infeasible_item_ids", []), "infeasible_item_ids"
        )
        if any(item_id not in known_items for item_id in infeasible_ids):
            raise ValueError("infeasible_item_ids references an unknown input item")
        return LabProposal(
            schema="vayca-lab-proposal.v1",
            case_id=scenario.case_id,
            conflict_status=conflict_status,
            resolution=resolution,
            infeasible_item_ids=infeasible_ids,
            unavailable_item_ids=unavailable,
            proposed_items=proposed_items,
            removed_from_schedule_ids=removed_ids,
            protected_commitments=protected,
            unverified_information=unverified,
            actions=actions,
            evidence_refs=list(dict.fromkeys(evidence_refs)),
            assistant_message=message,
            planner_proposal_id=proposal_id,
            planner_option_id=selected.get("id") if selected is not None else None,
        )
    except (TypeError, ValueError, KeyError, IndexError) as exc:
        return _invalid_proposal(scenario, planner_output, str(exc))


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
            json_safe(option)
            for option in planner_output.get("options", [])
            if isinstance(option, Mapping)
        ],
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
        }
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


def _observed_entities(trip: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    values = [*(trip.get("items") or []), *(trip.get("alternatives") or [])]
    if not values or any(not isinstance(value, Mapping) for value in values):
        raise AgentAdapterError("get_trip returned no usable itinerary items")
    return values


def _fixture_records(
    scenario: Scenario, observed_trip: Mapping[str, Any], field: str
) -> list[dict[str, Any]]:
    observed = observed_trip.get(field)
    if isinstance(observed, list):
        return [dict(value) for value in observed if isinstance(value, Mapping)]
    source = getattr(scenario.trip, field)
    return [value.model_dump(mode="json") for value in source]


def _departure_for_route(
    origin_id: str,
    entities: list[Mapping[str, Any]],
    arrival: Mapping[str, Any],
    current_arrival: str,
) -> str | None:
    arrival_ids = {arrival.get("id"), arrival.get("location_id")}
    if origin_id in arrival_ids:
        return current_arrival
    for item in entities:
        if origin_id in {item.get("id"), item.get("location_id")}:
            return str(item.get("end_at") or item.get("start_at") or "") or None
    return None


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
    observed_trip = trip_data.get("trip")
    if not isinstance(observed_trip, Mapping):
        raise AgentAdapterError("get_trip returned an invalid trip")
    trip_id = observed_trip.get("trip_id")
    current_arrival = observed_trip.get("current_arrival_at")
    if not isinstance(trip_id, str) or not isinstance(current_arrival, str):
        raise AgentAdapterError("get_trip omitted trip identity or current arrival")
    entities = _observed_entities(observed_trip)
    arrival = next((item for item in entities if item.get("kind") == "arrival"), None)
    if arrival is None:
        raise AgentAdapterError("get_trip returned no arrival item")
    observations = [trip_observation]
    seen_routes: set[tuple[str, str]] = set()
    for route in _fixture_records(scenario, observed_trip, "routes"):
        origin_id = route.get("origin_id")
        destination_id = route.get("destination_id")
        if not isinstance(origin_id, str) or not isinstance(destination_id, str):
            continue
        pair = (origin_id, destination_id)
        if pair in seen_routes:
            continue
        departure_at = _departure_for_route(origin_id, entities, arrival, current_arrival)
        if departure_at is None:
            continue
        seen_routes.add(pair)
        observations.append(
            await environment.call(
                "get_travel_time",
                {
                    "trip_id": trip_id,
                    "origin_id": origin_id,
                    "destination_id": destination_id,
                    "departure_at": departure_at,
                },
            )
        )
    seen_availability: set[tuple[str, str]] = set()
    for fact in _fixture_records(scenario, observed_trip, "availability"):
        activity_id = fact.get("activity_id")
        start_at = fact.get("start_at")
        if not isinstance(activity_id, str) or not isinstance(start_at, str):
            continue
        if activity_id not in {str(item.get("id")) for item in entities}:
            continue
        key = (activity_id, start_at)
        if key in seen_availability:
            continue
        seen_availability.add(key)
        observations.append(
            await environment.call(
                "check_availability",
                {"trip_id": trip_id, "activity_id": activity_id, "start_at": start_at},
            )
        )
    for observation in observations[1:]:
        if not observation.succeeded:
            raise AgentAdapterError(f"agent observation failed: {observation.error}")
    availability = {
        str(observation.arguments["activity_id"]): bool(observation.result.get("available"))
        for observation in observations
        if observation.name == "check_availability"
        and observation.succeeded
        and observation.result
        and "available" in observation.result
    }
    production_tenant, production_user, production_trip = _production_ids(scenario)
    options = _production_options(scenario.trip, availability)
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
    raw_output = json_safe(planner_output)
    trace.record(
        "agent.production_replanner",
        entrypoint="vayca_agent.services.itinerary_replanning.create_replan_proposal",
        raw_output=raw_output,
        proposal=raw_output,
        audit_events=json_safe(repo.audit_events),
    )
    model_metadata = None
    selection = None
    model_explanation = ""
    if real_model and isinstance(planner_output, Mapping):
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
    stored_output = json_safe(planner_output)
    if not isinstance(stored_output, dict):
        stored_output = {"raw_output": stored_output}
    return AgentRun(proposal=proposal, planner_output=stored_output, model=model_metadata)


__all__ = [
    "AgentAdapterError",
    "AgentRun",
    "AgentRunSkipped",
    "run_vayca_replanner",
]
