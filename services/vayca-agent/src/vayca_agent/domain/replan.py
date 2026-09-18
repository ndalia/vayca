"""Small, serializable contracts for request-scoped itinerary replans."""

from datetime import UTC, date, datetime
from typing import Literal

from pydantic import Field, field_validator

from .base import DomainModel

PreferenceStrength = Literal["hard", "strong", "soft"]
PreferenceScope = Literal["request", "day", "trip", "item"]
WeatherCondition = Literal[
    "rain", "storm", "snow", "wind", "heat", "clear", "weather_delay", "unknown"
]
WeatherAuthority = Literal["user_report", "provider"]


class ReplanPreference(DomainModel):
    """One request-scoped preference with its authority and provenance."""

    key: str = Field(min_length=1, max_length=80)
    value: str = Field(min_length=1, max_length=300)
    strength: PreferenceStrength
    scope: PreferenceScope = "request"
    source: str = Field(min_length=1, max_length=120)


class ReplanWeatherEvidence(DomainModel):
    """Small normalized weather observation used only for a scoped replan."""

    condition: WeatherCondition
    source: str = Field(min_length=1, max_length=120)
    authority: WeatherAuthority = "provider"
    confidence: float = Field(ge=0, le=1)
    target_date: date | None = None
    precipitation_probability: float | None = Field(default=None, ge=0, le=1)
    provider_condition: WeatherCondition | None = None
    forecast_at: datetime | None = None
    fetched_at: datetime | None = None

    @field_validator("forecast_at", "fetched_at")
    @classmethod
    def require_aware_timestamp(cls, value: datetime | None) -> datetime | None:
        if value is not None and (value.tzinfo is None or value.utcoffset() is None):
            raise ValueError("weather timestamps must include a timezone")
        return value.astimezone(UTC) if value is not None else None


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
    weather: ReplanWeatherEvidence | None = None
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
    "ReplanWeatherEvidence",
    "WeatherAuthority",
    "WeatherCondition",
]
