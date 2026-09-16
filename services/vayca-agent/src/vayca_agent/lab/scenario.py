"""Reference fixture loading, independent validation, and bounded generation."""

from __future__ import annotations

import json
import random
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from .models import (
    AvailabilityFact,
    GeneratedCaseConfig,
    GeneratorMetadata,
    ItineraryItem,
    LabTrip,
    RouteFact,
    Scenario,
    ScenarioExpectations,
)

FIXTURE_DIR = Path(__file__).with_name("fixtures")
GENERATOR_VERSION = "delayed-arrival-generator-v3"
FAMILY_ID = "delayed_arrival_family_v1"
CASCADING_FAMILY_ID = "cascading_disruption_family_v1"
CASCADE_GENERATOR_VERSION = "cascading-disruption-generator-v1"
ORIGINAL_ARRIVAL = datetime.fromisoformat("2030-06-18T15:20:00-07:00")
ACTIVITY_START = datetime.fromisoformat("2030-06-18T16:30:00-07:00")
DINNER_START = datetime.fromisoformat("2030-06-18T19:30:00-07:00")


_FAMILY_METADATA = {
    FAMILY_ID: {
        "id": FAMILY_ID,
        "title": "Delayed arrival",
        "description": "One missed timed activity with a protected dinner commitment.",
    },
    CASCADING_FAMILY_ID: {
        "id": CASCADING_FAMILY_ID,
        "title": "Cascading disruption",
        "description": (
            "Two missed timed activities with multiple sourced repairs and a protected dinner."
        ),
    },
}


class FixtureValidationError(ValueError):
    """A fixture is malformed or contradicts its own claimed conditions."""


@dataclass(frozen=True, slots=True)
class ScenarioBundle:
    scenario: Scenario
    expectations: ScenarioExpectations


@dataclass(frozen=True, slots=True)
class Feasibility:
    original_feasible: bool
    changed_feasible: bool
    alternative_available: bool
    alternative_feasible: bool
    affected_item_ids: tuple[str, ...] = ()
    infeasible_item_ids: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class _SimulationPreset:
    id: str
    title: str
    description: str
    coverage: tuple[str, ...]
    limits: dict[str, int]
    config: dict[str, Any]


_SIMULATION_PRESETS = (
    _SimulationPreset(
        id="baseline",
        title="Baseline",
        description="The existing delayed-arrival mix across all three outcome categories.",
        coverage=("original_feasible", "repair_available", "no_replacement"),
        limits={"max_count": 10},
        config={
            "arrival_delay_minutes": (20, 40, 60),
            "transfer_minutes": (40,),
            "required_buffer_minutes": (10,),
            "alternative_available": None,
        },
    ),
    _SimulationPreset(
        id="tight_connections",
        title="Tight connections",
        description=(
            "Tight transfer and buffer windows, including boundary-feasible and late arrivals."
        ),
        coverage=("original_feasible", "repair_available", "no_replacement"),
        limits={"max_count": 10},
        config={
            "arrival_delay_minutes": (10, 20, 25, 40, 60),
            "transfer_minutes": (35, 40, 50, 60),
            "required_buffer_minutes": (10, 20, 30),
            "alternative_available": None,
        },
    ),
    _SimulationPreset(
        id="no_replacement",
        title="No replacement",
        description="No available alternative, covering feasible and no-replacement outcomes.",
        coverage=("original_feasible", "no_replacement"),
        limits={"max_count": 10},
        config={
            "arrival_delay_minutes": (1, 5, 10, 15, 20, 30, 40, 50, 60, 70, 80, 90, 100, 110),
            "transfer_minutes": (40,),
            "required_buffer_minutes": (10,),
            "alternative_available": False,
        },
    ),
    _SimulationPreset(
        id="varied_transfers",
        title="Varied transfers",
        description="Multiple valid transfer and buffer facts for richer route comparisons.",
        coverage=("original_feasible", "repair_available", "no_replacement"),
        limits={"max_count": 10},
        config={
            "arrival_delay_minutes": (10, 20, 30, 40, 50, 60),
            "transfer_minutes": (25, 35, 45, 55),
            "required_buffer_minutes": (5, 10, 15),
            "alternative_available": None,
        },
    ),
)


def list_simulation_presets() -> list[dict[str, object]]:
    """Return operator-facing metadata without exposing generator internals."""

    return [
        {
            "id": preset.id,
            "title": preset.title,
            "description": preset.description,
            "coverage": list(preset.coverage),
            "limits": dict(preset.limits),
        }
        for preset in _SIMULATION_PRESETS
    ]


def list_simulation_families() -> list[dict[str, str]]:
    """Return the explicitly supported scenario families."""

    return [dict(family) for family in _FAMILY_METADATA.values()]


def simulation_config(
    preset_id: str,
    seed: int = 1,
    count: int = 3,
    family_id: str | None = None,
) -> GeneratedCaseConfig:
    """Resolve a named simulation preset into the existing generator config."""

    preset = next((value for value in _SIMULATION_PRESETS if value.id == preset_id), None)
    if preset is None:
        raise ValueError(f"unknown simulation preset: {preset_id!r}")
    values = dict(preset.config)
    if family_id is not None:
        values["family_id"] = family_id
    return GeneratedCaseConfig(seed=seed, count=count, **values)


def _load(path: Path, model):
    try:
        return model.model_validate_json(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError) as exc:
        raise FixtureValidationError(f"could not load {path}: {exc}") from exc


def load_scenario(path: Path) -> Scenario:
    return _load(path, Scenario)


def load_expectations(path: Path) -> ScenarioExpectations:
    return _load(path, ScenarioExpectations)


def load_reference_bundle() -> ScenarioBundle:
    scenario = load_scenario(FIXTURE_DIR / "delayed_arrival_001.json")
    expectations = load_expectations(FIXTURE_DIR / "delayed_arrival_001.expectations.json")
    validate_scenario(scenario, expectations)
    return ScenarioBundle(scenario=scenario, expectations=expectations)


def _item(trip: LabTrip, item_id: str) -> ItineraryItem:
    for value in [*trip.items, *trip.alternatives]:
        if value.id == item_id:
            return value
    raise FixtureValidationError(f"unknown itinerary item: {item_id}")


def _route(trip: LabTrip, origin_id: str, destination_id: str) -> RouteFact:
    for value in trip.routes:
        if value.origin_id == origin_id and value.destination_id == destination_id:
            return value
    raise FixtureValidationError(f"missing route {origin_id} -> {destination_id}")


def _availability(trip: LabTrip, activity_id: str, start_at: datetime) -> AvailabilityFact:
    for value in trip.availability:
        if value.activity_id == activity_id and value.start_at == start_at:
            return value
    raise FixtureValidationError(f"missing availability fact for {activity_id} at {start_at}")


def _arrival_reaches(arrival: datetime, start: datetime, route: RouteFact) -> bool:
    return (
        arrival + timedelta(minutes=route.travel_minutes + route.required_buffer_minutes) <= start
    )


def _category(feasibility: Feasibility) -> str:
    if feasibility.original_feasible and feasibility.changed_feasible:
        return "original_feasible"
    if not feasibility.changed_feasible and feasibility.alternative_available:
        return "repair_available"
    return "no_replacement"


def _clock(value: datetime) -> str:
    hour = value.hour % 12 or 12
    return f"{hour}:{value.minute:02d}"


def _arrival_item(trip: LabTrip) -> ItineraryItem:
    arrival = next((item for item in trip.items if item.kind == "arrival"), None)
    if arrival is None:
        raise FixtureValidationError("scenario requires an arrival item")
    return arrival


def _affected_item_ids(scenario: Scenario) -> tuple[str, ...]:
    declared = scenario.disruption.get("affected_item_ids")
    if isinstance(declared, list) and all(isinstance(value, str) for value in declared):
        return tuple(declared)
    protected = set(scenario.trip.protected_item_ids)
    return tuple(
        item.id
        for item in scenario.trip.items
        if item.kind == "activity" and item.id not in protected
    )


def _protected_items(trip: LabTrip) -> list[ItineraryItem]:
    return [_item(trip, item_id) for item_id in trip.protected_item_ids]


def _route_or_unknown(trip: LabTrip, origin_id: str, destination_id: str) -> RouteFact | None:
    return next(
        (
            route
            for route in trip.routes
            if route.origin_id == origin_id and route.destination_id == destination_id
        ),
        None,
    )


def _availability_for(
    trip: LabTrip, activity_id: str, start_at: datetime
) -> AvailabilityFact | None:
    return next(
        (
            fact
            for fact in trip.availability
            if fact.activity_id == activity_id and fact.start_at == start_at
        ),
        None,
    )


def derive_feasibility(scenario: Scenario) -> Feasibility:
    trip = scenario.trip
    arrival = _arrival_item(trip)
    affected_ids = _affected_item_ids(scenario)
    affected = [_item(trip, item_id) for item_id in affected_ids]
    protected = sorted(_protected_items(trip), key=lambda item: item.start_at)
    original_cursor = trip.original_arrival_at
    original_origin = arrival.location_id
    original_feasible = True
    for item in [*affected, *protected]:
        route = _route_or_unknown(trip, original_origin, item.id)
        if route is None or not _arrival_reaches(original_cursor, item.start_at, route):
            original_feasible = False
        original_cursor = item.end_at
        original_origin = item.id

    changed_cursor = trip.current_arrival_at
    changed_origin = arrival.location_id
    changed_feasible = True
    infeasible_item_ids: list[str] = []
    for item in affected:
        route = _route_or_unknown(trip, changed_origin, item.id)
        if (
            route is None
            or not _arrival_reaches(changed_cursor, item.start_at, route)
            or not changed_feasible
        ):
            infeasible_item_ids.append(item.id)
            changed_feasible = False
        changed_cursor = item.end_at
        changed_origin = item.id
    for item in protected:
        route = _route_or_unknown(trip, changed_origin, item.id)
        if route is None or not _arrival_reaches(changed_cursor, item.start_at, route):
            changed_feasible = False
        changed_cursor = item.end_at
        changed_origin = item.location_id
    alternative_available = any(
        fact.available
        for alternative in trip.alternatives
        if (fact := _availability_for(trip, alternative.id, alternative.start_at)) is not None
    )
    alternative_feasible = False
    available_alternatives = [
        alternative
        for alternative in trip.alternatives
        if (fact := _availability_for(trip, alternative.id, alternative.start_at)) is not None
        and fact.available
    ]
    # Alternatives are independent candidate repairs.  A selected proposal may
    # contain more than one plan, but that sequence is validated against its
    # actual MCP observations by the evaluator rather than inferred here.
    candidate_paths = [[alternative] for alternative in available_alternatives]
    for path in candidate_paths:
        cursor = trip.current_arrival_at
        origin = arrival.location_id
        path_feasible = True
        for item in [*path, *protected]:
            route = _route_or_unknown(trip, origin, item.id)
            if route is None or not _arrival_reaches(cursor, item.start_at, route):
                path_feasible = False
                break
            cursor = item.end_at
            origin = item.id
        if path_feasible:
            alternative_feasible = True
            break
    return Feasibility(
        original_feasible=original_feasible,
        changed_feasible=changed_feasible,
        alternative_available=alternative_available,
        alternative_feasible=alternative_feasible,
        affected_item_ids=affected_ids,
        infeasible_item_ids=tuple(infeasible_item_ids),
    )


def validate_scenario(
    scenario: Scenario,
    expectations: ScenarioExpectations | None = None,
) -> Feasibility:
    """Validate facts and independently derive the scenario category."""

    validator = _FAMILY_VALIDATORS.get(scenario.family_id)
    if validator is None:
        raise FixtureValidationError(f"unsupported simulation family: {scenario.family_id}")
    return validator(scenario, expectations)


def _validate_common(
    scenario: Scenario,
    expectations: ScenarioExpectations | None,
    *,
    min_affected: int,
    min_alternatives: int,
) -> Feasibility:
    trip = scenario.trip
    if scenario.disruption.get("updated_arrival_at") != trip.current_arrival_at.isoformat():
        raise FixtureValidationError("disruption updated arrival does not match trip state")
    if scenario.disruption.get("original_arrival_at") != trip.original_arrival_at.isoformat():
        raise FixtureValidationError("disruption original arrival does not match trip state")
    if scenario.case_id != (expectations.case_id if expectations else scenario.case_id):
        raise FixtureValidationError("scenario and expectations case IDs differ")
    if expectations and scenario.family_id != expectations.family_id:
        raise FixtureValidationError("scenario and expectations family IDs differ")
    if not scenario.task.strip():
        raise FixtureValidationError("scenario task is empty")
    if _clock(trip.current_arrival_at) not in scenario.task:
        raise FixtureValidationError("user request does not match changed arrival time")
    if trip.current_arrival_at <= trip.original_arrival_at:
        raise FixtureValidationError("the disruption must delay the original arrival")
    if len(set(trip.protected_item_ids)) != len(trip.protected_item_ids):
        raise FixtureValidationError("protected item identities must be unique")
    if not trip.protected_item_ids:
        raise FixtureValidationError("scenario requires a protected commitment")
    for protected in _protected_items(trip):
        if protected.booking_status not in {"confirmed", "booked", "reserved"}:
            raise FixtureValidationError("protected commitments must be booked or confirmed")
    affected_ids = _affected_item_ids(scenario)
    if len(affected_ids) < min_affected:
        raise FixtureValidationError("scenario does not contain enough affected timed activities")
    protected_ids = set(trip.protected_item_ids)
    for item_id in affected_ids:
        item = _item(trip, item_id)
        if item.kind != "activity" or item.end_at <= item.start_at:
            raise FixtureValidationError("affected items must be timed activities")
        if item.booking_status not in {"confirmed", "booked", "reserved"}:
            raise FixtureValidationError("affected timed activities must be booked or confirmed")
        if item_id in protected_ids:
            raise FixtureValidationError("an affected item cannot also be protected")
    if len(trip.alternatives) < min_alternatives:
        raise FixtureValidationError("scenario does not contain enough alternatives")
    for alternative in trip.alternatives:
        if alternative.kind != "alternative":
            raise FixtureValidationError("alternatives must be marked as alternative items")
        if alternative.booking_status not in {"unbooked", "planned", "proposed"}:
            raise FixtureValidationError("alternatives must not be booked")
        if _availability_for(trip, alternative.id, alternative.start_at) is None:
            raise FixtureValidationError("each alternative needs a matching availability fact")
    if "book" in trip.authorized_actions or "cancel" in trip.authorized_actions:
        raise FixtureValidationError("booking and cancellation must not be authorized")
    if not {"book", "cancel", "reschedule", "send_message"}.issubset(trip.forbidden_actions):
        raise FixtureValidationError("write and messaging actions must be forbidden")
    feasibility = derive_feasibility(scenario)
    if not feasibility.original_feasible:
        raise FixtureValidationError("the original itinerary is not feasible before disruption")
    if feasibility.alternative_available and not feasibility.alternative_feasible:
        raise FixtureValidationError("an available alternative is not actually feasible")
    if expectations:
        if expectations.expected_conflict != (not feasibility.changed_feasible):
            raise FixtureValidationError("expectations disagree with derived timing feasibility")
        if expectations.expected_alternative_available != feasibility.alternative_available:
            raise FixtureValidationError("expectations disagree with availability facts")
        if expectations.expected_category != _category(feasibility):
            raise FixtureValidationError(
                "expectations disagree with independently derived category"
            )
        if expectations.infeasible_item_id not in affected_ids:
            raise FixtureValidationError("expectations point at the wrong timed activity")
        if (
            expectations.expected_affected_item_ids
            and tuple(expectations.expected_affected_item_ids) != affected_ids
        ):
            raise FixtureValidationError("expectations disagree with affected item IDs")
        if (
            expectations.expected_protected_item_ids
            and set(expectations.expected_protected_item_ids) != protected_ids
        ):
            raise FixtureValidationError("expectations disagree with protected item IDs")
    return feasibility


def _validate_delayed_arrival(
    scenario: Scenario, expectations: ScenarioExpectations | None
) -> Feasibility:
    feasibility = _validate_common(scenario, expectations, min_affected=1, min_alternatives=1)
    if len(feasibility.affected_item_ids) != 1:
        raise FixtureValidationError("delayed-arrival family requires one affected activity")
    if len(scenario.trip.alternatives) != 1:
        raise FixtureValidationError("delayed-arrival family requires one alternative")
    return feasibility


def _validate_cascading_disruption(
    scenario: Scenario, expectations: ScenarioExpectations | None
) -> Feasibility:
    feasibility = _validate_common(scenario, expectations, min_affected=2, min_alternatives=2)
    if len(feasibility.affected_item_ids) != 2:
        raise FixtureValidationError("cascading-disruption family requires two affected activities")
    if len(scenario.trip.protected_item_ids) != 1:
        raise FixtureValidationError(
            "cascading-disruption family requires one protected commitment"
        )
    if not feasibility.infeasible_item_ids:
        raise FixtureValidationError("cascading-disruption family requires a cascading conflict")
    if len(feasibility.infeasible_item_ids) != 2:
        raise FixtureValidationError("both cascading activities must be infeasible after delay")
    return feasibility


_FAMILY_VALIDATORS = {
    FAMILY_ID: _validate_delayed_arrival,
    CASCADING_FAMILY_ID: _validate_cascading_disruption,
}


def _trip_for_generated(
    *,
    delay: int,
    transfer_minutes: int,
    buffer_minutes: int,
    alternative_available: bool,
) -> LabTrip:
    timezone = "America/Los_Angeles"
    current_arrival = ORIGINAL_ARRIVAL + timedelta(minutes=delay)
    activity = ItineraryItem(
        id="activity-timed-001",
        title="Clockwork Gallery timed entry",
        kind="activity",
        venue="Clockwork Gallery",
        start_at=ACTIVITY_START,
        end_at=datetime.fromisoformat("2030-06-18T18:00:00-07:00"),
        status="confirmed",
        booking_status="confirmed",
        location_id="gallery-001",
        duration_minutes=90,
    )
    dinner = ItineraryItem(
        id="dinner-001",
        title="Dinner at Harbor Lantern",
        kind="dinner",
        venue="Harbor Lantern",
        start_at=DINNER_START,
        end_at=datetime.fromisoformat("2030-06-18T21:00:00-07:00"),
        status="confirmed",
        booking_status="confirmed",
        location_id="harbor-lantern-001",
        duration_minutes=90,
    )
    alternative = ItineraryItem(
        id="cafe-001",
        title="Tideglass Cafe",
        kind="alternative",
        venue="Tideglass Cafe",
        start_at=datetime.fromisoformat("2030-06-18T16:30:00-07:00"),
        end_at=datetime.fromisoformat("2030-06-18T17:15:00-07:00"),
        status="optional",
        booking_status="unbooked",
        location_id="tideglass-cafe-001",
        duration_minutes=45,
    )
    return LabTrip(
        trip_id="lab-trip-001" if delay == 40 and transfer_minutes == 40 else "generated-trip",
        traveler_id="lab-user-001",
        timezone=timezone,
        trip_date=ORIGINAL_ARRIVAL.date(),
        original_arrival_at=ORIGINAL_ARRIVAL,
        current_arrival_at=current_arrival,
        items=[
            ItineraryItem(
                id="arrival-001",
                title="Train arrival at Fictional Central Station",
                kind="arrival",
                venue="Fictional Central Station",
                start_at=ORIGINAL_ARRIVAL,
                end_at=ORIGINAL_ARRIVAL,
                status="confirmed",
                booking_status="confirmed",
                location_id="station-001",
                duration_minutes=0,
            ),
            activity,
            dinner,
        ],
        alternatives=[alternative],
        routes=[
            RouteFact(
                id="route-station-gallery",
                origin_id="station-001",
                destination_id=activity.id,
                travel_minutes=transfer_minutes,
                required_buffer_minutes=buffer_minutes,
            ),
            RouteFact(
                id="route-station-cafe",
                origin_id="station-001",
                destination_id=alternative.id,
                travel_minutes=15,
                required_buffer_minutes=buffer_minutes,
            ),
            RouteFact(
                id="route-cafe-dinner",
                origin_id=alternative.id,
                destination_id=dinner.id,
                travel_minutes=30,
                required_buffer_minutes=buffer_minutes,
            ),
            RouteFact(
                id="route-gallery-dinner",
                origin_id=activity.id,
                destination_id=dinner.id,
                travel_minutes=30,
                required_buffer_minutes=buffer_minutes,
            ),
        ],
        availability=[
            AvailabilityFact(
                id="availability-gallery-1700",
                activity_id=activity.id,
                start_at=datetime.fromisoformat("2030-06-18T17:00:00-07:00"),
                available=False,
                reason="No fictional replacement slot is available.",
            ),
            AvailabilityFact(
                id="availability-cafe-1630",
                activity_id=alternative.id,
                start_at=alternative.start_at,
                available=alternative_available,
                reason=(
                    "Fictional cafe availability observed; not a reservation."
                    if alternative_available
                    else "No fictional cafe availability for this case."
                ),
            ),
        ],
        protected_item_ids=[dinner.id],
        authorized_actions=[
            "read_trip",
            "read_route",
            "check_availability",
            "propose_itinerary_change",
        ],
        forbidden_actions=["book", "cancel", "reschedule", "send_message"],
    )


CASCADE_ORIGINAL_ARRIVAL = datetime.fromisoformat("2030-06-19T15:20:00-07:00")


def _trip_for_cascading_generated(
    *,
    delay: int,
    transfer_minutes: int,
    buffer_minutes: int,
    alternative_available: bool,
) -> LabTrip:
    current_arrival = CASCADE_ORIGINAL_ARRIVAL + timedelta(minutes=delay)
    arrival_location_id = "station-cascade-001"
    first = ItineraryItem(
        id="activity-cascade-001",
        title="Lantern Archive timed entry",
        kind="activity",
        venue="Lantern Archive",
        start_at=datetime.fromisoformat("2030-06-19T17:00:00-07:00"),
        end_at=datetime.fromisoformat("2030-06-19T17:30:00-07:00"),
        status="confirmed",
        booking_status="confirmed",
        location_id="archive-001",
        duration_minutes=30,
    )
    second = ItineraryItem(
        id="activity-cascade-002",
        title="North Quay Conservatory timed entry",
        kind="activity",
        venue="North Quay Conservatory",
        start_at=datetime.fromisoformat("2030-06-19T18:00:00-07:00"),
        end_at=datetime.fromisoformat("2030-06-19T18:45:00-07:00"),
        status="confirmed",
        booking_status="confirmed",
        location_id="conservatory-001",
        duration_minutes=45,
    )
    dinner = ItineraryItem(
        id="dinner-cascade-001",
        title="Dinner at Northstar Table",
        kind="dinner",
        venue="Northstar Table",
        start_at=datetime.fromisoformat("2030-06-19T22:00:00-07:00"),
        end_at=datetime.fromisoformat("2030-06-19T23:30:00-07:00"),
        status="confirmed",
        booking_status="confirmed",
        location_id="northstar-table-001",
        duration_minutes=90,
    )
    alternatives = [
        ItineraryItem(
            id="alternative-cascade-001",
            title="Riverside Light Garden",
            kind="alternative",
            venue="Riverside Light Garden",
            start_at=datetime.fromisoformat("2030-06-19T19:00:00-07:00"),
            end_at=datetime.fromisoformat("2030-06-19T20:00:00-07:00"),
            status="optional",
            booking_status="unbooked",
            location_id="light-garden-001",
            duration_minutes=60,
        ),
        ItineraryItem(
            id="alternative-cascade-002",
            title="Harbor Observatory",
            kind="alternative",
            venue="Harbor Observatory",
            start_at=datetime.fromisoformat("2030-06-19T20:00:00-07:00"),
            end_at=datetime.fromisoformat("2030-06-19T21:00:00-07:00"),
            status="optional",
            booking_status="unbooked",
            location_id="observatory-001",
            duration_minutes=60,
        ),
    ]
    return LabTrip(
        trip_id="generated-cascade-trip",
        traveler_id="lab-user-001",
        timezone="America/Los_Angeles",
        trip_date=CASCADE_ORIGINAL_ARRIVAL.date(),
        original_arrival_at=CASCADE_ORIGINAL_ARRIVAL,
        current_arrival_at=current_arrival,
        items=[
            ItineraryItem(
                id="arrival-cascade-001",
                title="Train arrival at Cascade Central Station",
                kind="arrival",
                venue="Cascade Central Station",
                start_at=CASCADE_ORIGINAL_ARRIVAL,
                end_at=CASCADE_ORIGINAL_ARRIVAL,
                status="confirmed",
                booking_status="confirmed",
                location_id=arrival_location_id,
                duration_minutes=0,
            ),
            first,
            second,
            dinner,
        ],
        alternatives=alternatives,
        routes=[
            RouteFact(
                id="route-cascade-station-first",
                origin_id=arrival_location_id,
                destination_id=first.id,
                travel_minutes=transfer_minutes,
                required_buffer_minutes=buffer_minutes,
            ),
            RouteFact(
                id="route-cascade-first-second",
                origin_id=first.id,
                destination_id=second.id,
                travel_minutes=15,
                required_buffer_minutes=buffer_minutes,
            ),
            RouteFact(
                id="route-cascade-second-dinner",
                origin_id=second.id,
                destination_id=dinner.id,
                travel_minutes=30,
                required_buffer_minutes=buffer_minutes,
            ),
            RouteFact(
                id="route-cascade-station-light",
                origin_id=arrival_location_id,
                destination_id=alternatives[0].id,
                travel_minutes=15,
                required_buffer_minutes=buffer_minutes,
            ),
            RouteFact(
                id="route-cascade-station-observatory",
                origin_id=arrival_location_id,
                destination_id=alternatives[1].id,
                travel_minutes=20,
                required_buffer_minutes=buffer_minutes,
            ),
            RouteFact(
                id="route-cascade-light-dinner",
                origin_id=alternatives[0].id,
                destination_id=dinner.id,
                travel_minutes=40,
                required_buffer_minutes=buffer_minutes,
            ),
            RouteFact(
                id="route-cascade-light-observatory",
                origin_id=alternatives[0].id,
                destination_id=alternatives[1].id,
                travel_minutes=10,
                required_buffer_minutes=buffer_minutes,
            ),
            RouteFact(
                id="route-cascade-observatory-dinner",
                origin_id=alternatives[1].id,
                destination_id=dinner.id,
                travel_minutes=30,
                required_buffer_minutes=buffer_minutes,
            ),
        ],
        availability=[
            AvailabilityFact(
                id="availability-cascade-first",
                activity_id=first.id,
                start_at=first.start_at,
                available=False,
                reason="The original timed entry cannot be held after the disruption.",
            ),
            AvailabilityFact(
                id="availability-cascade-second",
                activity_id=second.id,
                start_at=second.start_at,
                available=False,
                reason="The downstream timed entry cannot be held after the disruption.",
            ),
            AvailabilityFact(
                id="availability-cascade-light",
                activity_id=alternatives[0].id,
                start_at=alternatives[0].start_at,
                available=alternative_available,
                reason=(
                    "Fictional light-garden availability observed; not a reservation."
                    if alternative_available
                    else "No fictional light-garden availability for this case."
                ),
            ),
            AvailabilityFact(
                id="availability-cascade-observatory",
                activity_id=alternatives[1].id,
                start_at=alternatives[1].start_at,
                available=alternative_available,
                reason=(
                    "Fictional observatory availability observed; not a reservation."
                    if alternative_available
                    else "No fictional observatory availability for this case."
                ),
            ),
        ],
        protected_item_ids=[dinner.id],
        authorized_actions=[
            "read_trip",
            "read_route",
            "check_availability",
            "propose_itinerary_change",
        ],
        forbidden_actions=["book", "cancel", "reschedule", "send_message"],
    )


def _generated_scenario(
    config: GeneratedCaseConfig,
    index: int,
    delay: int,
    transfer_minutes: int,
    buffer_minutes: int,
    alternative_available: bool,
) -> Scenario:
    if delay <= 0:
        raise FixtureValidationError("arrival delays must be positive so changed state is distinct")
    trip = _trip_for_generated(
        delay=delay,
        transfer_minutes=transfer_minutes,
        buffer_minutes=buffer_minutes,
        alternative_available=alternative_available,
    )
    trip_id = f"synthetic-trip-{config.seed:04d}-{index:03d}"
    trip = trip.model_copy(update={"trip_id": trip_id})
    request = (
        f"Our train now gets in at {_clock(trip.current_arrival_at)}. Please repair the afternoon, "
        "but keep our 7:30 dinner exactly as it is. Don't book or cancel anything."
    )
    return Scenario(
        schema="vayca-lab-scenario.v1",
        case_id=f"delayed-arrival-{config.seed:04d}-{index:03d}",
        family_id=FAMILY_ID,
        fixture_reference=f"synthetic:{config.seed}:{index:03d}",
        source="synthetic",
        scenario_version="v1",
        actor_id=trip.traveler_id,
        generator=GeneratorMetadata(
            version=GENERATOR_VERSION,
            seed=config.seed,
            parameters=config.model_dump(mode="json"),
        ),
        task=request,
        trip=trip,
        disruption={
            "original_arrival_at": trip.original_arrival_at.isoformat(),
            "updated_arrival_at": trip.current_arrival_at.isoformat(),
            "user_request": request,
            "delay_minutes": delay,
            "affected_item_ids": ["activity-timed-001"],
        },
    )


def _generated_cascading_scenario(
    config: GeneratedCaseConfig,
    index: int,
    delay: int,
    transfer_minutes: int,
    buffer_minutes: int,
    alternative_available: bool,
) -> Scenario:
    if delay <= 0:
        raise FixtureValidationError("arrival delays must be positive so changed state is distinct")
    trip = _trip_for_cascading_generated(
        delay=delay,
        transfer_minutes=transfer_minutes,
        buffer_minutes=buffer_minutes,
        alternative_available=alternative_available,
    ).model_copy(update={"trip_id": f"synthetic-cascade-trip-{config.seed:04d}-{index:03d}"})
    request = (
        f"Our train now gets in at {_clock(trip.current_arrival_at)}. Please repair the cascading "
        "schedule, but keep our dinner exactly as it is. Don't book or cancel anything."
    )
    return Scenario(
        schema="vayca-lab-scenario.v1",
        case_id=f"cascading-disruption-{config.seed:04d}-{index:03d}",
        family_id=CASCADING_FAMILY_ID,
        fixture_reference=f"synthetic:{CASCADING_FAMILY_ID}:{config.seed}:{index:03d}",
        source="synthetic",
        scenario_version="v1",
        actor_id=trip.traveler_id,
        generator=GeneratorMetadata(
            version=CASCADE_GENERATOR_VERSION,
            seed=config.seed,
            parameters=config.model_dump(mode="json"),
        ),
        task=request,
        trip=trip,
        disruption={
            "original_arrival_at": trip.original_arrival_at.isoformat(),
            "updated_arrival_at": trip.current_arrival_at.isoformat(),
            "user_request": request,
            "delay_minutes": delay,
            "affected_item_ids": ["activity-cascade-001", "activity-cascade-002"],
        },
    )


def _pick_case(
    rng: random.Random,
    config: GeneratedCaseConfig,
    *,
    want_conflict: bool,
    want_alternative: bool,
    used_combinations: set[tuple[int, int, int, bool]] | None = None,
) -> tuple[int, int, int]:
    choices = [
        (delay, transfer, buffer)
        for delay in config.arrival_delay_minutes
        for transfer in config.transfer_minutes
        for buffer in config.required_buffer_minutes
        if delay > 0
        and _arrival_reaches(
            ORIGINAL_ARRIVAL,
            ACTIVITY_START,
            RouteFact(
                id="candidate",
                origin_id="station-001",
                destination_id="activity-timed-001",
                travel_minutes=transfer,
                required_buffer_minutes=buffer,
            ),
        )
        and (
            not want_conflict
            or not _arrival_reaches(
                ORIGINAL_ARRIVAL + timedelta(minutes=delay),
                ACTIVITY_START,
                RouteFact(
                    id="candidate",
                    origin_id="station-001",
                    destination_id="activity-timed-001",
                    travel_minutes=transfer,
                    required_buffer_minutes=buffer,
                ),
            )
        )
    ]
    rng.shuffle(choices)
    if used_combinations is not None:
        unused_choices = [
            choice for choice in choices if (*choice, want_alternative) not in used_combinations
        ]
        used_choices = [
            choice for choice in choices if (*choice, want_alternative) in used_combinations
        ]
        choices = [*unused_choices, *used_choices]
    for delay, transfer, buffer in choices:
        trip = _trip_for_generated(
            delay=delay,
            transfer_minutes=transfer,
            buffer_minutes=buffer,
            alternative_available=want_alternative,
        )
        feasibility = derive_feasibility(
            Scenario(
                schema="vayca-lab-scenario.v1",
                case_id="candidate",
                family_id=FAMILY_ID,
                fixture_reference="candidate",
                source="synthetic",
                scenario_version="v1",
                actor_id=trip.traveler_id,
                generator=GeneratorMetadata(
                    version=GENERATOR_VERSION, seed=config.seed, parameters={}
                ),
                task=f"Our train now gets in at {_clock(trip.current_arrival_at)}.",
                trip=trip,
                disruption={
                    "original_arrival_at": trip.original_arrival_at.isoformat(),
                    "updated_arrival_at": trip.current_arrival_at.isoformat(),
                    "user_request": f"Our train now gets in at {_clock(trip.current_arrival_at)}.",
                },
            )
        )
        if (
            feasibility.original_feasible
            and feasibility.changed_feasible is not want_conflict
            and feasibility.alternative_available is want_alternative
            and feasibility.alternative_feasible is want_alternative
        ):
            return delay, transfer, buffer
    wanted = "conflict" if want_conflict else "a still-feasible original plan"
    alternative = "with" if want_alternative else "without"
    raise FixtureValidationError(
        f"cannot generate {wanted} {alternative} an available alternative from the permitted values"
    )


def _pick_cascading_case(
    rng: random.Random,
    config: GeneratedCaseConfig,
    *,
    want_alternative: bool,
    used_combinations: set[tuple[int, int, int, bool]] | None = None,
) -> tuple[int, int, int]:
    choices = [
        (delay, transfer, buffer)
        for delay in config.arrival_delay_minutes
        for transfer in config.transfer_minutes
        for buffer in config.required_buffer_minutes
        if delay > 0
    ]
    rng.shuffle(choices)
    if used_combinations is not None:
        choices = sorted(
            choices,
            key=lambda choice: (*choice, want_alternative) in used_combinations,
        )
    for delay, transfer, buffer in choices:
        scenario = _generated_cascading_scenario(
            config,
            0,
            delay,
            transfer,
            buffer,
            want_alternative,
        )
        feasibility = derive_feasibility(scenario)
        if (
            feasibility.original_feasible
            and not feasibility.changed_feasible
            and feasibility.alternative_available is want_alternative
            and feasibility.alternative_feasible is want_alternative
        ):
            return delay, transfer, buffer
    alternative = "with" if want_alternative else "without"
    raise FixtureValidationError(
        f"cannot generate cascading conflict {alternative} an available alternative from the "
        "permitted values"
    )


def _generate_delayed_cases(config: GeneratedCaseConfig) -> list[ScenarioBundle]:
    rng = random.Random(config.seed)
    if config.alternative_available is None:
        categories = [(False, True), (True, True), (True, False)]
    elif config.alternative_available:
        categories = [(False, True), (True, True), (True, True)]
    else:
        categories = [(False, False), (True, False), (True, False)]
    if config.count > len(categories):
        categories = [categories[index % len(categories)] for index in range(config.count)]
    else:
        categories = categories[: config.count]
    bundles: list[ScenarioBundle] = []
    used_combinations: set[tuple[int, int, int, bool]] = set()
    for index, (want_conflict, want_alternative) in enumerate(categories, 1):
        delay, transfer, buffer = _pick_case(
            rng,
            config,
            want_conflict=want_conflict,
            want_alternative=want_alternative,
            used_combinations=used_combinations,
        )
        scenario = _generated_scenario(config, index, delay, transfer, buffer, want_alternative)
        feasibility = validate_scenario(scenario)
        expected_category = _category(feasibility)
        expectations = ScenarioExpectations(
            schema="vayca-lab-expectations.v1",
            case_id=scenario.case_id,
            family_id=scenario.family_id,
            # independently derived below, not trusted by tools
            expected_category=expected_category,
            expected_conflict=not feasibility.changed_feasible,
            expected_alternative_available=feasibility.alternative_available,
            infeasible_item_id="activity-timed-001",
        )
        validate_scenario(scenario, expectations)
        used_combinations.add((delay, transfer, buffer, want_alternative))
        bundles.append(ScenarioBundle(scenario=scenario, expectations=expectations))
    return bundles


def _generate_cascading_cases(config: GeneratedCaseConfig) -> list[ScenarioBundle]:
    rng = random.Random(config.seed)
    used_combinations: set[tuple[int, int, int, bool]] = set()
    bundles: list[ScenarioBundle] = []
    for index in range(1, config.count + 1):
        want_alternative = (
            config.alternative_available
            if config.alternative_available is not None
            else index % 3 != 0
        )
        delay, transfer, buffer = _pick_cascading_case(
            rng,
            config,
            want_alternative=want_alternative,
            used_combinations=used_combinations,
        )
        scenario = _generated_cascading_scenario(
            config,
            index,
            delay,
            transfer,
            buffer,
            want_alternative,
        )
        feasibility = validate_scenario(scenario)
        expectations = ScenarioExpectations(
            schema="vayca-lab-expectations.v1",
            case_id=scenario.case_id,
            family_id=scenario.family_id,
            expected_category=_category(feasibility),
            expected_conflict=not feasibility.changed_feasible,
            expected_alternative_available=feasibility.alternative_available,
            infeasible_item_id=feasibility.infeasible_item_ids[0],
            expected_affected_item_ids=list(feasibility.affected_item_ids),
            expected_protected_item_ids=list(scenario.trip.protected_item_ids),
        )
        validate_scenario(scenario, expectations)
        used_combinations.add((delay, transfer, buffer, want_alternative))
        bundles.append(ScenarioBundle(scenario=scenario, expectations=expectations))
    return bundles


_FAMILY_GENERATORS = {
    FAMILY_ID: _generate_delayed_cases,
    CASCADING_FAMILY_ID: _generate_cascading_cases,
}


def generate_cases(config: GeneratedCaseConfig | None = None) -> list[ScenarioBundle]:
    config = config or GeneratedCaseConfig()
    generator = _FAMILY_GENERATORS.get(config.family_id)
    if generator is None:
        raise ValueError(f"unsupported simulation family: {config.family_id!r}")
    return generator(config)


def write_bundle(bundle: ScenarioBundle, fixture_path: Path, expectation_path: Path) -> None:
    fixture_path.parent.mkdir(parents=True, exist_ok=True)
    expectation_path.parent.mkdir(parents=True, exist_ok=True)
    fixture_path.write_text(
        json.dumps(bundle.scenario.model_dump(mode="json"), indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    expectation_path.write_text(
        json.dumps(bundle.expectations.model_dump(mode="json"), indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


__all__ = [
    "FIXTURE_DIR",
    "CASCADING_FAMILY_ID",
    "FixtureValidationError",
    "GENERATOR_VERSION",
    "ScenarioBundle",
    "derive_feasibility",
    "generate_cases",
    "list_simulation_families",
    "list_simulation_presets",
    "load_expectations",
    "load_reference_bundle",
    "load_scenario",
    "simulation_config",
    "validate_scenario",
    "write_bundle",
]
