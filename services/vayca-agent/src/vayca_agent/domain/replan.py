"""Small, serializable contracts for request-scoped itinerary replans."""

from typing import Literal

from pydantic import Field

from .base import DomainModel

PreferenceStrength = Literal["hard", "strong", "soft"]
PreferenceScope = Literal["request", "day", "trip", "item"]


class ReplanPreference(DomainModel):
    """One request-scoped preference with its authority and provenance."""

    key: str = Field(min_length=1, max_length=80)
    value: str = Field(min_length=1, max_length=300)
    strength: PreferenceStrength
    scope: PreferenceScope = "request"
    source: str = Field(min_length=1, max_length=120)


class ReplanItemDecision(DomainModel):
    """The smallest explainable decision made for one existing itinerary item."""

    item_id: str = Field(min_length=1, max_length=80)
    decision: Literal["affected", "unaffected", "preserved"]
    reason: str = Field(min_length=1, max_length=240)
    dependencies: list[str] = Field(default_factory=list, max_length=12)


class ReplanStateChanges(DomainModel):
    """Observable request state and item-level impact; no graph persistence required."""

    schema_id: Literal["itinerary-replan-state.v1"] = Field(
        default="itinerary-replan-state.v1", alias="schema"
    )
    preferences: list[ReplanPreference] = Field(default_factory=list, max_length=12)
    affected: list[ReplanItemDecision] = Field(default_factory=list, max_length=100)
    unaffected: list[ReplanItemDecision] = Field(default_factory=list, max_length=100)
    preserved: list[ReplanItemDecision] = Field(default_factory=list, max_length=100)
    unsatisfied: list[ReplanItemDecision] = Field(default_factory=list, max_length=100)
    unsupported: list[str] = Field(default_factory=list, max_length=12)


class ReplanDecisionMetadata(DomainModel):
    """Compact dependency metadata for replay and operator inspection."""

    schema_id: Literal["itinerary-replan-decisions.v1"] = Field(
        default="itinerary-replan-decisions.v1", alias="schema"
    )
    dependencies: list[str] = Field(default_factory=list, max_length=24)
    decisions_evaluated: int = Field(default=0, ge=0)
    decisions_invalidated: int = Field(default=0, ge=0)
    decisions_preserved: int = Field(default=0, ge=0)
    decisions: list[ReplanItemDecision] = Field(default_factory=list, max_length=100)


__all__ = [
    "PreferenceScope",
    "PreferenceStrength",
    "ReplanDecisionMetadata",
    "ReplanItemDecision",
    "ReplanPreference",
    "ReplanStateChanges",
]
