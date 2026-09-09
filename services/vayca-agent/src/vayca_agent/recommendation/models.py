"""Typed contracts for the provider-neutral recommendation pipeline."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Any
from uuid import UUID, uuid4

from pydantic import Field

from vayca_agent.domain.base import DomainModel


class RecommendationTier(StrEnum):
    PROVEN = "PROVEN"
    TRUSTED = "TRUSTED"
    DISCOVERY = "DISCOVERY"
    INSUFFICIENT_EVIDENCE = "INSUFFICIENT_EVIDENCE"
    REJECTED = "REJECTED"


class RecommendationMode(StrEnum):
    SAFE = "SAFE"
    BALANCED = "BALANCED"
    DISCOVERY = "DISCOVERY"


class LocationIntent(StrEnum):
    NEAR_CURRENT_LOCATION = "NEAR_CURRENT_LOCATION"
    NEAR_DESTINATION = "NEAR_DESTINATION"
    ALONG_ROUTE = "ALONG_ROUTE"
    NEAR_NEXT_ITINERARY_STOP = "NEAR_NEXT_ITINERARY_STOP"
    BETWEEN_STOPS = "BETWEEN_STOPS"
    NEAR_PREVIOUS_STOP = "NEAR_PREVIOUS_STOP"
    NEAR_HOTEL = "NEAR_HOTEL"
    WITHIN_ITINERARY_GAP = "WITHIN_ITINERARY_GAP"
    FLEXIBLE = "FLEXIBLE"


class DetourPreference(StrEnum):
    MINIMIZE_DETOURS = "MINIMIZE_DETOURS"
    SMALL_DETOURS_OK = "SMALL_DETOURS_OK"
    DESTINATION_WORTHY = "DESTINATION_WORTHY"
    UNKNOWN = "UNKNOWN"


class ProviderEvidence(DomainModel):
    """Provider-owned observation; retention is controlled outside the ranking model."""

    source_type: str = Field(min_length=1, max_length=80)
    source_name: str = Field(min_length=1, max_length=120)
    signal_type: str = Field(min_length=1, max_length=80)
    value: Any = None
    normalized_value: float | None = Field(default=None, ge=0, le=1)
    observed_at: datetime
    expires_at: datetime | None = None
    reliability_weight: float = Field(default=0.5, ge=0, le=1)
    metadata: dict[str, Any] = Field(default_factory=dict)


class ProviderRetentionPolicy(DomainModel):
    """Retention contract for provider-derived evidence."""

    provider: str = Field(min_length=1, max_length=100)
    retain_identifier: bool = True
    retain_raw_value: bool = False
    freshness_ttl_seconds: int = Field(default=86_400, ge=0)


class EvidenceFreshness(DomainModel):
    observed_at: datetime
    expires_at: datetime | None = None

    def score(self, now: datetime) -> float:
        if self.expires_at is None:
            return 0.75
        if now >= self.expires_at:
            return 0.0
        total = (self.expires_at - self.observed_at).total_seconds()
        remaining = (self.expires_at - now).total_seconds()
        return max(0.0, min(1.0, remaining / total)) if total > 0 else 0.0


class RecommendationPolicy(DomainModel):
    """Inspectable recommendation eligibility policy, not an LLM instruction."""

    id: str = Field(min_length=1, max_length=80)
    version: int = Field(ge=1)
    mode: RecommendationMode = RecommendationMode.SAFE
    min_proven_confidence: float = Field(ge=0, le=1)
    min_proven_quality: float = Field(ge=0, le=1)
    min_trusted_confidence: float = Field(ge=0, le=1)
    min_trusted_quality: float = Field(ge=0, le=1)
    min_discovery_confidence: float = Field(ge=0, le=1)
    min_reviews_for_trusted: int = Field(default=10, ge=0)
    min_reviews_for_proven: int = Field(default=50, ge=0)
    allow_trusted: bool = True
    allow_discovery: bool = False
    score_weights: dict[str, float] = Field(
        default_factory=lambda: {
            "base": 0.45,
            "quality": 0.40,
            "route": 0.10,
            "itinerary": 0.05,
        },
        max_length=12,
    )
    intent_profiles: list[RecommendationWeightProfile] = Field(
        default_factory=list, max_length=12
    )


class RecommendationWeightProfile(DomainModel):
    """Versioned, inspectable weight override for a natural-language intent."""

    id: str = Field(min_length=1, max_length=80)
    terms: list[str] = Field(min_length=1, max_length=20)
    weights: dict[str, float] = Field(min_length=1, max_length=12)


class PlaceAssessment(DomainModel):
    """Derived quality/confidence assessment kept separate from provider identity."""

    tier: RecommendationTier
    eligible: bool
    global_quality_score: float = Field(ge=0, le=1)
    recommendation_confidence: float = Field(ge=0, le=1)
    bayesian_rating: float | None = Field(default=None, ge=0, le=5)
    popularity_score: float = Field(ge=0, le=1)
    source_consensus_score: float = Field(ge=0, le=1)
    freshness_score: float = Field(ge=0, le=1)
    data_quality_score: float = Field(ge=0, le=1)
    rating_percentile: float = Field(default=0.5, ge=0, le=1)
    review_volume_percentile: float = Field(default=0.5, ge=0, le=1)
    popularity_percentile: float = Field(default=0.5, ge=0, le=1)
    rejection_reasons: list[str] = Field(default_factory=list, max_length=20)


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
    location_intent: LocationIntent = LocationIntent.FLEXIBLE
    travel_mode: str | None = Field(default=None, max_length=30)
    available_minutes: int | None = Field(default=None, ge=0, le=24 * 60)
    detour_preference: DetourPreference = DetourPreference.UNKNOWN
    route_origin: str | None = Field(default=None, max_length=500)
    route_destination: str | None = Field(default=None, max_length=500)
    baseline_route_minutes: int | None = Field(default=None, ge=0, le=24 * 60)
    next_stop_at: datetime | None = None
    hotel_location: str | None = Field(default=None, max_length=500)
    current_user_state: str | None = Field(default=None, max_length=100)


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
    policy: str = Field(default="PROVEN_ONLY", max_length=80)
    provider_call_budget: int = Field(default=25, ge=1, le=100)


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
    assessment: PlaceAssessment | None = None
    route_fit_score: float | None = Field(default=None, ge=0, le=1)
    itinerary_fit_score: float | None = Field(default=None, ge=0, le=1)
    detour_minutes: float | None = Field(default=None, ge=0)
    score_breakdown: RecommendationScore | None = None


class RecommendationScore(DomainModel):
    """Inspectable score components; only the final score is shown by default."""

    global_quality: float = Field(ge=0, le=1)
    quality_confidence: float = Field(ge=0, le=1)
    context_relevance: float = Field(ge=0, le=1)
    personalization: float = Field(default=0, ge=0, le=1)
    social_affinity: float = Field(default=0, ge=0, le=1)
    itinerary_fit: float = Field(ge=0, le=1)
    route_fit: float = Field(ge=0, le=1)
    detour_penalty: float = Field(default=0, ge=0, le=1)
    final: float = Field(ge=0, le=1)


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
    assessment: PlaceAssessment | None = None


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
    policy: str = "PROVEN_ONLY"
    requested_count: int = Field(default=0, ge=0)
    returned_count: int = Field(default=0, ge=0)
    tier_counts: dict[str, int] = Field(default_factory=dict)
    policy_version: int = Field(default=1, ge=1)
    feature_version: str = Field(default="features-v1", max_length=80)
    ranking_profile: str = Field(default="default", max_length=80)
    provider_calls: int = Field(default=0, ge=0)
    provider_failures: int = Field(default=0, ge=0)
    provider_latency_ms: int = Field(default=0, ge=0)
