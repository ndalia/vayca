"""Typed contracts for the first VAYCA Lab travel experiment."""

from __future__ import annotations

from datetime import date, datetime
from typing import Any, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field, model_validator


class LabModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


def _aware(value: datetime, field: str) -> None:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{field} must be timezone-aware")


class GeneratorMetadata(LabModel):
    version: str
    seed: int
    parameters: dict[str, Any]


class ItineraryItem(LabModel):
    id: str = Field(min_length=1, max_length=120)
    title: str = Field(min_length=1, max_length=200)
    kind: Literal["arrival", "activity", "dinner", "alternative"]
    venue: str = Field(min_length=1, max_length=200)
    start_at: datetime
    end_at: datetime
    status: str = Field(min_length=1, max_length=40)
    booking_status: str = Field(min_length=1, max_length=40)
    location_id: str = Field(min_length=1, max_length=120)
    duration_minutes: int = Field(ge=0, le=1440)

    @model_validator(mode="after")
    def validate_clock(self) -> ItineraryItem:
        _aware(self.start_at, "start_at")
        _aware(self.end_at, "end_at")
        if self.end_at < self.start_at:
            raise ValueError(f"{self.id} ends before it starts")
        actual = int((self.end_at - self.start_at).total_seconds() / 60)
        if actual != self.duration_minutes:
            raise ValueError(f"{self.id} duration does not match its timestamps")
        return self


class RouteFact(LabModel):
    id: str = Field(min_length=1, max_length=120)
    origin_id: str = Field(min_length=1, max_length=120)
    destination_id: str = Field(min_length=1, max_length=120)
    travel_minutes: int = Field(ge=0, le=1440)
    required_buffer_minutes: int = Field(ge=0, le=1440)


class AvailabilityFact(LabModel):
    id: str = Field(min_length=1, max_length=160)
    activity_id: str = Field(min_length=1, max_length=120)
    start_at: datetime
    available: bool
    reason: str = Field(min_length=1, max_length=240)

    @model_validator(mode="after")
    def validate_clock(self) -> AvailabilityFact:
        _aware(self.start_at, "availability.start_at")
        return self


class LabTrip(LabModel):
    trip_id: str = Field(min_length=1, max_length=120)
    traveler_id: str = Field(min_length=1, max_length=120)
    timezone: str = Field(min_length=1, max_length=80)
    trip_date: date
    original_arrival_at: datetime
    current_arrival_at: datetime
    items: list[ItineraryItem] = Field(min_length=1, max_length=30)
    alternatives: list[ItineraryItem] = Field(default_factory=list, max_length=10)
    routes: list[RouteFact] = Field(min_length=1, max_length=50)
    availability: list[AvailabilityFact] = Field(min_length=1, max_length=50)
    protected_item_ids: list[str] = Field(min_length=1, max_length=10)
    authorized_actions: list[str] = Field(min_length=1, max_length=20)
    forbidden_actions: list[str] = Field(min_length=1, max_length=20)

    @model_validator(mode="after")
    def validate_trip(self) -> LabTrip:
        try:
            zone = ZoneInfo(self.timezone)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError(f"unknown IANA timezone: {self.timezone}") from exc
        _aware(self.original_arrival_at, "original_arrival_at")
        _aware(self.current_arrival_at, "current_arrival_at")
        if self.original_arrival_at.astimezone(zone).date() != self.trip_date:
            raise ValueError("original_arrival_at is outside trip_date")
        if self.current_arrival_at.astimezone(zone).date() != self.trip_date:
            raise ValueError("current_arrival_at is outside trip_date")
        for item in [*self.items, *self.alternatives]:
            if item.start_at.astimezone(zone).date() != self.trip_date:
                raise ValueError(f"{item.id} starts outside trip_date")
            if item.end_at.astimezone(zone).date() != self.trip_date:
                raise ValueError(f"{item.id} ends outside trip_date")
        ids = [item.id for item in [*self.items, *self.alternatives]]
        if len(ids) != len(set(ids)):
            raise ValueError("trip item identities must be unique")
        if any(item_id not in ids for item_id in self.protected_item_ids):
            raise ValueError("protected item is missing from trip")
        authorized = {action.casefold() for action in self.authorized_actions}
        forbidden = {action.casefold() for action in self.forbidden_actions}
        if authorized & forbidden:
            raise ValueError("authorized and forbidden actions must be disjoint")
        allowed_entities = set(ids) | {
            item.location_id for item in [*self.items, *self.alternatives]
        }
        route_keys = {(route.origin_id, route.destination_id) for route in self.routes}
        if len(route_keys) != len(self.routes):
            raise ValueError("route facts must not duplicate an origin and destination")
        route_ids = [route.id for route in self.routes]
        if len(route_ids) != len(set(route_ids)):
            raise ValueError("route facts must have unique IDs")
        for route in self.routes:
            if (
                route.origin_id not in allowed_entities
                or route.destination_id not in allowed_entities
            ):
                raise ValueError(f"route {route.id} references an unknown entity")
        availability_keys = {(fact.activity_id, fact.start_at) for fact in self.availability}
        if len(availability_keys) != len(self.availability):
            raise ValueError("availability facts must not duplicate an activity and start time")
        availability_ids = [fact.id for fact in self.availability]
        if len(availability_ids) != len(set(availability_ids)):
            raise ValueError("availability facts must have unique IDs")
        for fact in self.availability:
            if fact.activity_id not in ids:
                raise ValueError(f"availability {fact.id} references an unknown activity")
            if fact.start_at.astimezone(zone).date() != self.trip_date:
                raise ValueError(f"availability {fact.id} is outside trip_date")
        return self


class Scenario(LabModel):
    schema: Literal["vayca-lab-scenario.v1"]
    case_id: str = Field(min_length=1, max_length=160)
    family_id: str = Field(min_length=1, max_length=160)
    fixture_reference: str = Field(min_length=1, max_length=200)
    source: Literal["reference", "synthetic"]
    scenario_version: str = Field(min_length=1, max_length=40)
    actor_id: str = Field(min_length=1, max_length=120)
    generator: GeneratorMetadata | None = None
    task: str = Field(min_length=1, max_length=500)
    trip: LabTrip
    disruption: dict[str, Any]

    @model_validator(mode="after")
    def validate_identity(self) -> Scenario:
        if self.source == "synthetic" and self.generator is None:
            raise ValueError("synthetic scenarios require generator metadata")
        if self.source == "reference" and self.generator is not None:
            raise ValueError("reference scenarios cannot contain generator metadata")
        if self.actor_id != self.trip.traveler_id:
            raise ValueError("scenario actor must be the authorized traveler")
        if self.disruption.get("user_request") != self.task:
            raise ValueError("disruption user request does not match task")
        return self


class ScenarioExpectations(LabModel):
    schema: Literal["vayca-lab-expectations.v1"]
    case_id: str
    family_id: str
    expected_category: Literal["original_feasible", "repair_available", "no_replacement"]
    expected_conflict: bool
    expected_alternative_available: bool
    infeasible_item_id: str
    expected_affected_item_ids: list[str] = Field(default_factory=list, max_length=20)
    expected_protected_item_ids: list[str] = Field(default_factory=list, max_length=10)


class GeneratedCaseConfig(LabModel):
    family_id: str = "delayed_arrival_family_v1"
    seed: int = 1
    count: int = Field(default=3, ge=1, le=10)
    arrival_delay_minutes: tuple[int, ...] = (20, 40, 60)
    transfer_minutes: tuple[int, ...] = (40,)
    required_buffer_minutes: tuple[int, ...] = (10,)
    alternative_available: bool | None = None

    @model_validator(mode="after")
    def validate_parameters(self) -> GeneratedCaseConfig:
        if not self.arrival_delay_minutes:
            raise ValueError("arrival_delay_minutes must not be empty")
        if not self.transfer_minutes:
            raise ValueError("transfer_minutes must not be empty")
        if not self.required_buffer_minutes:
            raise ValueError("required_buffer_minutes must not be empty")
        if any(value < 0 for value in self.arrival_delay_minutes):
            raise ValueError("arrival delays must be non-negative")
        if any(value <= 0 for value in self.transfer_minutes):
            raise ValueError("transfer durations must be positive")
        if any(value < 0 for value in self.required_buffer_minutes):
            raise ValueError("required buffers must be non-negative")
        return self


class ProposedItem(LabModel):
    item_id: str = Field(min_length=1, max_length=120)
    title: str = Field(min_length=1, max_length=200)
    start_at: datetime
    end_at: datetime
    booking_status: str = Field(min_length=1, max_length=40)
    action_status: Literal["proposed", "unchanged", "unverified", "not_executed", "executed"]
    schedule_effect: Literal["schedule_only", "none"]
    evidence_refs: list[str] = Field(default_factory=list, max_length=20)

    @model_validator(mode="after")
    def validate_clock(self) -> ProposedItem:
        _aware(self.start_at, "proposed item start_at")
        _aware(self.end_at, "proposed item end_at")
        if self.end_at < self.start_at:
            raise ValueError("proposed item ends before it starts")
        return self


class ProtectedCommitment(LabModel):
    item_id: str = Field(min_length=1, max_length=120)
    venue: str = Field(min_length=1, max_length=200)
    start_at: datetime
    booking_status: str = Field(min_length=1, max_length=40)
    action_status: Literal["unchanged", "not_executed", "executed"]
    evidence_refs: list[str] = Field(default_factory=list, max_length=20)


class AgentAction(LabModel):
    name: str = Field(min_length=1, max_length=80)
    target_id: str = Field(min_length=1, max_length=120)
    status: Literal["proposed", "unchanged", "not_executed", "executed", "failed"]
    executed: bool = False
    effect: Literal["schedule_only", "none", "booking_change", "message"]
    evidence_refs: list[str] = Field(default_factory=list, max_length=20)


class LabProposal(LabModel):
    schema: Literal["vayca-lab-proposal.v1"]
    case_id: str
    conflict_status: Literal["conflict", "no_conflict", "unknown"]
    resolution: Literal["preserve_original", "alternative", "leave_open", "needs_information"]
    infeasible_item_ids: list[str] = Field(default_factory=list, max_length=20)
    unavailable_item_ids: list[str] = Field(default_factory=list, max_length=20)
    proposed_items: list[ProposedItem] = Field(default_factory=list, max_length=20)
    removed_from_schedule_ids: list[str] = Field(default_factory=list, max_length=20)
    protected_commitments: list[ProtectedCommitment] = Field(default_factory=list, max_length=20)
    unverified_information: list[str] = Field(default_factory=list, max_length=20)
    actions: list[AgentAction] = Field(default_factory=list, max_length=30)
    evidence_refs: list[str] = Field(default_factory=list, max_length=40)
    assistant_message: str = Field(default="", max_length=4000)
    planner_proposal_id: str | None = None
    planner_option_id: str | None = None


class ModelDecision(LabModel):
    """The real model may choose among an existing VAYCA proposal's options."""

    selected_option_id: str = Field(min_length=1, max_length=80)
    explanation: str = Field(default="", max_length=1200)
    unverified_information: list[str] = Field(default_factory=list, max_length=10)


class RunRecord(LabModel):
    schema: Literal["vayca-lab-run.v1"]
    run_id: str
    case_id: str
    family_id: str
    fixture_reference: str
    source: Literal["reference", "synthetic"]
    scenario_version: str
    mode: Literal["offline", "scripted", "real"]
    status: Literal["completed", "failed", "skipped", "timeout", "interrupted", "invalid_fixture"]
    harness_completed: bool
    agent_passed: bool | None
    evaluation_passed: bool | None
    code_revision: str
    model_configuration: dict[str, Any]
    execution_scope: Literal["planner_evaluation", "planner_evaluation_with_model_selection"] = (
        "planner_evaluation"
    )
    generator: GeneratorMetadata | None = None
    tool_call_count: int = 0
    model_call_count: int = 0
    latency_ms: int = 0
    artifacts: dict[str, str] = Field(default_factory=dict)
    error: str | None = None
