"""Typed contracts for the provider-neutral recommendation pipeline."""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

from pydantic import Field

from vayca_agent.domain.base import DomainModel


class RecommendationIntent(DomainModel):
    """Soft intent extracted from a request; it is not permanent user taste."""

    raw_query: str = Field(min_length=1, max_length=500)
    terms: list[str] = Field(default_factory=list, max_length=30)
    cuisines: list[str] = Field(default_factory=list, max_length=20)
    vibes: list[str] = Field(default_factory=list, max_length=20)
    avoid: list[str] = Field(default_factory=list, max_length=20)


class RecommendationConstraints(DomainModel):
    """Hard or request-scoped constraints, separate from soft intent."""

    price_max: int | None = Field(default=None, ge=1, le=4)
    dietary_required: list[str] = Field(default_factory=list, max_length=12)
    max_travel_minutes: int | None = Field(default=None, ge=0, le=24 * 60)
    party_size: int | None = Field(default=None, ge=1, le=100)
    open_at: datetime | None = None


class TripContext(DomainModel):
    """Optional contextual signals supplied by the trip/agent boundary."""

    trip_id: UUID | None = None
    destination: str | None = Field(default=None, max_length=300)
    current_location: str | None = Field(default=None, max_length=500)
    current_latitude: float | None = Field(default=None, ge=-90, le=90)
    current_longitude: float | None = Field(default=None, ge=-180, le=180)
    next_commitment_location: str | None = Field(default=None, max_length=500)
    weather_condition: str | None = Field(default=None, max_length=200)
    energy: str | None = Field(default=None, max_length=50)
    recent_categories: list[str] = Field(default_factory=list, max_length=30)
    recent_cuisines: list[str] = Field(default_factory=list, max_length=30)


class RecommendationRequest(DomainModel):
    """Stable input contract consumed by retrieval, ranking and explanations."""

    request_id: UUID = Field(default_factory=uuid4)
    user_id: UUID | None = None
    participant_user_ids: list[UUID] = Field(default_factory=list, max_length=20)
    entity_type: str = Field(min_length=1, max_length=80)
    query: str = Field(min_length=1, max_length=500)
    intent: RecommendationIntent | None = None
    constraints: RecommendationConstraints = Field(default_factory=RecommendationConstraints)
    context: TripContext = Field(default_factory=TripContext)
    limit: int = Field(default=5, ge=1, le=20)
    pack_id: str | None = Field(default=None, max_length=100)
    pack_version: int | None = Field(default=None, ge=1)


class Place(DomainModel):
    """Normalized place/experience data; provider-specific fields stay in metadata."""

    id: str = Field(min_length=1, max_length=500)
    entity_type: str = Field(min_length=1, max_length=80)
    provider: str = Field(min_length=1, max_length=100)
    provider_id: str | None = Field(default=None, max_length=500)
    name: str = Field(min_length=1, max_length=300)
    address: str | None = Field(default=None, max_length=500)
    latitude: float | None = Field(default=None, ge=-90, le=90)
    longitude: float | None = Field(default=None, ge=-180, le=180)
    categories: list[str] = Field(default_factory=list, max_length=30)
    cuisines: list[str] = Field(default_factory=list, max_length=30)
    price_level: int | None = Field(default=None, ge=1, le=4)
    rating: float | None = Field(default=None, ge=0, le=5)
    review_count: int | None = Field(default=None, ge=0)
    opening_hours: dict[str, Any] = Field(default_factory=dict)
    dietary_features: list[str] = Field(default_factory=list, max_length=30)
    reservable: bool | None = None
    website: str | None = Field(default=None, max_length=2_000)
    phone: str | None = Field(default=None, max_length=100)
    description: str = Field(default="", max_length=5_000)
    metadata: dict[str, Any] = Field(default_factory=dict)


class RecommendationCandidate(DomainModel):
    """A normalized place plus the position returned by retrieval."""

    place: Place
    retrieval_position: int = Field(ge=1)


class FilterDecision(DomainModel):
    passed: bool
    reason: str | None = Field(default=None, max_length=100)


class FeatureValue(DomainModel):
    name: str = Field(min_length=1, max_length=100)
    raw_value: float | None = None
    normalized_value: float = Field(ge=0, le=1)
    available: bool = True
    explanation: str = Field(default="", max_length=300)


class FeatureContribution(DomainModel):
    name: str = Field(min_length=1, max_length=100)
    raw_value: float | None = None
    normalized_value: float = Field(ge=0, le=1)
    weight: float = Field(ge=0, le=1)
    contribution: float
    explanation: str = Field(default="", max_length=300)


class RankedCandidate(DomainModel):
    place: Place
    score: float
    retrieval_position: int = Field(ge=1)
    contributions: list[FeatureContribution] = Field(default_factory=list, max_length=50)
    reasons: list[str] = Field(default_factory=list, max_length=10)


class RecommendationCandidateEvaluation(DomainModel):
    """Filter and ranking outcome retained for durable recommendation provenance."""

    place: Place
    retrieval_position: int = Field(ge=1)
    passed_filters: bool
    filter_reason: str | None = Field(default=None, max_length=100)
    rank_position: int | None = Field(default=None, ge=1)
    score: float | None = None
    contributions: list[FeatureContribution] = Field(default_factory=list, max_length=50)
    reasons: list[str] = Field(default_factory=list, max_length=10)


class RecommendationResult(DomainModel):
    request_id: UUID
    pack_id: str
    pack_version: int = Field(ge=1)
    ranking_strategy: str = Field(min_length=1, max_length=100)
    ranking_version: str = Field(min_length=1, max_length=100)
    retrieved_count: int = Field(ge=0)
    filtered_count: int = Field(ge=0)
    filter_reasons: dict[str, int] = Field(default_factory=dict)
    candidate_evaluations: list[RecommendationCandidateEvaluation] = Field(
        default_factory=list, max_length=100
    )
    results: list[RankedCandidate] = Field(default_factory=list, max_length=20)
