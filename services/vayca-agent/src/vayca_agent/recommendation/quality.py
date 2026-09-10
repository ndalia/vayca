"""Evidence-weighted cold-start quality and confidence gating."""

from __future__ import annotations

import json
import math
from collections.abc import Sequence
from datetime import UTC, datetime
from functools import lru_cache
from pathlib import Path
from statistics import median

from .models import (
    Place,
    PlaceAssessment,
    RecommendationPolicy,
    RecommendationTier,
)

_POLICY_ROOT = Path(__file__).resolve().parents[1] / "recommendation_policies"


@lru_cache(maxsize=8)
def load_policy(policy_id: str = "PROVEN_ONLY") -> RecommendationPolicy:
    path = _POLICY_ROOT / f"{policy_id.lower()}.json"
    try:
        raw = json.loads(path.read_text())
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"recommendation policy is unavailable: {policy_id}") from exc
    return RecommendationPolicy.model_validate(raw)


def assess_place(
    place: Place,
    comparable_places: Sequence[Place] = (),
    *,
    policy: RecommendationPolicy | None = None,
    now: datetime | None = None,
) -> PlaceAssessment:
    """Score quality and trust independently; no provider field is treated as quality."""

    policy = policy or load_policy()
    now = now or datetime.now(UTC)
    metadata = place.metadata
    status = str(metadata.get("business_status") or metadata.get("operating_status") or "").upper()
    if _freshness(metadata, now) <= 0:
        return PlaceAssessment(
            tier=RecommendationTier.REJECTED,
            eligible=False,
            global_quality_score=0,
            recommendation_confidence=0,
            popularity_score=0,
            source_consensus_score=0,
            freshness_score=0,
            data_quality_score=0,
            rejection_reasons=["stale_evidence"],
        )
    if status in {"CLOSED_PERMANENTLY", "CLOSED", "PERMANENTLY_CLOSED"}:
        return PlaceAssessment(
            tier=RecommendationTier.REJECTED,
            eligible=False,
            global_quality_score=0,
            recommendation_confidence=0,
            popularity_score=0,
            source_consensus_score=0,
            freshness_score=0,
            data_quality_score=0,
            rejection_reasons=["closed_permanently"],
        )

    comparable = [
        item
        for item in comparable_places
        if item.entity_type == place.entity_type and item.rating is not None
    ]
    ratings = [item.rating for item in comparable if item.rating is not None]
    expected_rating = sum(ratings) / len(ratings) if ratings else 4.0
    counts = [item.review_count for item in comparable if (item.review_count or 0) > 0]
    prior_reviews = max(20.0, min(200.0, float(median(counts)) if counts else 50.0))
    review_count = max(0, place.review_count or 0)
    bayesian_rating = (
        ((review_count / (review_count + prior_reviews)) * place.rating)
        + ((prior_reviews / (review_count + prior_reviews)) * expected_rating)
        if place.rating is not None
        else None
    )
    max_reviews = max([review_count, *(counts or [1])])
    log_popularity = (
        min(1.0, math.log1p(review_count) / math.log1p(max_reviews)) if max_reviews else 0
    )
    rating_percentile = _percentile(place.rating, ratings)
    review_volume_percentile = _percentile(review_count, [*counts, review_count])
    popularity_percentile = review_volume_percentile
    popularity = (log_popularity + popularity_percentile) / 2
    review_confidence = 1 - math.exp(-review_count / prior_reviews) if review_count else 0
    existence = _bounded(metadata.get("existence_confidence"), 0.8)
    operational = 1.0 if status in {"OPERATIONAL", "OPEN"} else 0.75
    consensus = _bounded(metadata.get("source_consensus_score"), _source_consensus(metadata))
    editorial = _bounded(metadata.get("editorial_score"), 0.0)
    freshness = _freshness(metadata, now)
    data_quality = _data_quality(place)
    quality_weights = {
        "bayesian_rating": 0.42,
        "popularity": 0.20,
        "editorial": 0.10,
        "consensus": 0.10,
        "freshness": 0.08,
        "data_quality": 0.10,
        **policy.quality_weights,
    }
    quality = _weighted(
        (
            None if bayesian_rating is None else (bayesian_rating - 1) / 4,
            quality_weights["bayesian_rating"],
        ),
        (popularity, quality_weights["popularity"]),
        (editorial, quality_weights["editorial"]),
        (consensus, quality_weights["consensus"]),
        (freshness, quality_weights["freshness"]),
        (data_quality, quality_weights["data_quality"]),
    )
    confidence = _weighted(
        (existence, 0.30),
        (review_confidence, 0.30),
        (operational, 0.15),
        (consensus, 0.15),
        (freshness, 0.10),
    )
    thresholds = _thresholds(place, policy)
    reasons = []
    if bayesian_rating is None:
        reasons.append("missing_rating_evidence")
    if review_count < prior_reviews:
        reasons.append("limited_review_volume")
    if status not in {"OPERATIONAL", "OPEN"}:
        reasons.append("operating_status_not_confirmed")
    tier = (
        RecommendationTier.DISCOVERY
        if bayesian_rating is None
        and editorial <= 0
        and place.provider in {"web_search", "google_grounding"}
        else RecommendationTier.INSUFFICIENT_EVIDENCE
        if bayesian_rating is None and editorial <= 0
        else _tier(quality, confidence, review_count, policy, thresholds)
    )
    eligible = _eligible(tier, confidence, policy, thresholds)
    if not eligible and tier not in {
        RecommendationTier.REJECTED,
        RecommendationTier.INSUFFICIENT_EVIDENCE,
    }:
        reasons.append("below_policy_threshold")
    return PlaceAssessment(
        tier=tier,
        eligible=eligible,
        global_quality_score=quality,
        recommendation_confidence=confidence,
        bayesian_rating=bayesian_rating,
        popularity_score=popularity,
        source_consensus_score=consensus,
        freshness_score=freshness,
        data_quality_score=data_quality,
        rating_percentile=rating_percentile,
        review_volume_percentile=review_volume_percentile,
        popularity_percentile=popularity_percentile,
        rejection_reasons=reasons,
    )


def _tier(
    quality: float,
    confidence: float,
    review_count: int,
    policy: RecommendationPolicy,
    thresholds: dict[str, float | int],
) -> RecommendationTier:
    if (
        review_count >= thresholds["min_reviews_for_proven"]
        and quality >= thresholds["min_proven_quality"]
        and confidence >= thresholds["min_proven_confidence"]
    ):
        return RecommendationTier.PROVEN
    if (
        review_count >= thresholds["min_reviews_for_trusted"]
        and quality >= thresholds["min_trusted_quality"]
        and confidence >= thresholds["min_trusted_confidence"]
    ):
        return RecommendationTier.TRUSTED
    if confidence >= thresholds["min_discovery_confidence"]:
        return RecommendationTier.DISCOVERY
    return RecommendationTier.INSUFFICIENT_EVIDENCE


def _eligible(
    tier: RecommendationTier,
    confidence: float,
    policy: RecommendationPolicy,
    thresholds: dict[str, float | int],
) -> bool:
    if tier is RecommendationTier.PROVEN:
        return confidence >= thresholds["min_proven_confidence"]
    if tier is RecommendationTier.TRUSTED:
        return policy.allow_trusted and confidence >= thresholds["min_trusted_confidence"]
    return policy.allow_discovery and tier is RecommendationTier.DISCOVERY


def _bounded(value, fallback: float) -> float:
    return max(0.0, min(1.0, float(value))) if isinstance(value, (int, float)) else fallback


def _freshness(metadata: dict, now: datetime) -> float:
    value = _bounded(metadata.get("freshness_score"), 0.75)
    expires_at = metadata.get("evidence_expires_at")
    if isinstance(expires_at, str):
        try:
            expires_at = datetime.fromisoformat(expires_at)
        except ValueError:
            expires_at = None
    if isinstance(expires_at, datetime):
        if expires_at.tzinfo is None:
            expires_at = expires_at.replace(tzinfo=UTC)
        if now >= expires_at:
            return 0.0
    return value


def _weighted(*parts: tuple[float | None, float]) -> float:
    usable = [(value, weight) for value, weight in parts if value is not None]
    total = sum(weight for _, weight in usable) or 1.0
    return max(0.0, min(1.0, sum(value * weight for value, weight in usable) / total))


def _source_consensus(metadata: dict) -> float:
    count = metadata.get("evidence_source_count", 1)
    if not isinstance(count, int):
        count = 1
    return min(1.0, 0.55 + max(count - 1, 0) * 0.15)


def _data_quality(place: Place) -> float:
    fields = (
        bool(place.address),
        place.latitude is not None and place.longitude is not None,
        bool(place.categories),
        bool(place.website),
        bool(place.name),
    )
    return sum(fields) / len(fields)


def _thresholds(place: Place, policy: RecommendationPolicy) -> dict[str, float | int]:
    """Select a category/market override while preserving a conservative floor."""

    defaults: dict[str, float | int] = {
        "min_proven_confidence": policy.min_proven_confidence,
        "min_proven_quality": policy.min_proven_quality,
        "min_trusted_confidence": policy.min_trusted_confidence,
        "min_trusted_quality": policy.min_trusted_quality,
        "min_discovery_confidence": policy.min_discovery_confidence,
        "min_reviews_for_trusted": policy.min_reviews_for_trusted,
        "min_reviews_for_proven": policy.min_reviews_for_proven,
    }
    floors: dict[str, float | int] = {
        "min_proven_confidence": 0.60,
        "min_proven_quality": 0.55,
        "min_trusted_confidence": 0.45,
        "min_trusted_quality": 0.45,
        "min_discovery_confidence": 0.25,
        "min_reviews_for_trusted": 3,
        "min_reviews_for_proven": 10,
    }
    density = place.metadata.get("market_density")
    keys = (
        f"{place.entity_type}:{density}" if isinstance(density, str) and density else None,
        place.entity_type,
        "default",
    )
    for key in keys:
        if key is None:
            continue
        override = policy.threshold_overrides.get(key)
        if isinstance(override, dict):
            for field, value in override.items():
                if field in defaults and isinstance(value, (int, float)):
                    # ponytail: overrides may only lower thresholds to a conservative floor.
                    bounded = max(0, value) if "reviews" in field else max(0.0, min(1.0, value))
                    defaults[field] = max(floors[field], bounded)
            break
    return defaults


def _percentile(value: float | int | None, values: Sequence[float | int]) -> float:
    if value is None or not values:
        return 0.5
    return sum(item <= value for item in values) / len(values)


__all__ = ["assess_place", "load_policy"]
