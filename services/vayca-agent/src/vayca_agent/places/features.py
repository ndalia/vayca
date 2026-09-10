"""Deterministic recommendation features from VAYCA evidence.

Taste, friend evidence, and similar-taste evidence are deliberately separate
inputs.  A private observation from another user is ignored unless the caller
has already established an explicit friend sharing grant.
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping, Sequence
from typing import Any

from pydantic import Field

from vayca_agent.domain.base import DomainModel
from vayca_agent.recommendation.models import FeatureContribution, FeatureValue


class TasteSignal(DomainModel):
    """Explicit user taste evidence, usually sourced from ``Preference``."""

    attribute: str = Field(min_length=1, max_length=100)
    value: float = Field(ge=-1, le=1)
    confidence: float = Field(default=1, ge=0, le=1)
    source: str = Field(default="explicit_user", min_length=1, max_length=100)
    explicit: bool = True
    user_id: str | None = None


class FriendSignal(DomainModel):
    """An explicitly shared friend outcome for a canonical place."""

    place_id: str = Field(min_length=1, max_length=200)
    interaction: str = Field(min_length=1, max_length=60)
    relationship_strength: float = Field(default=1, ge=0, le=1)
    source_user_id: str | None = None
    shared: bool = False
    explicit: bool = True


class SimilarTasteSignal(DomainModel):
    """Separate, bounded similarity evidence; it is never treated as friendship."""

    place_id: str = Field(min_length=1, max_length=200)
    score: float = Field(ge=0, le=1)
    evidence_count: int = Field(default=0, ge=0)
    source: str = Field(default="similar_taste", min_length=1, max_length=100)


class FeatureContext(DomainModel):
    """Small request context accepted by the local ranker."""

    query: str = ""
    categories: list[str] = Field(default_factory=list, max_length=30)
    cuisines: list[str] = Field(default_factory=list, max_length=30)
    sequence_context: list[str] = Field(default_factory=list, max_length=30)
    latitude: float | None = Field(default=None, ge=-90, le=90)
    longitude: float | None = Field(default=None, ge=-180, le=180)
    radius_m: float | None = Field(default=None, ge=0, le=500_000)
    budget_currency: str | None = None
    budget_expected: float | None = Field(default=None, ge=0)


DEFAULT_FEATURE_WEIGHTS: dict[str, float] = {
    "semantic_match": 0.22,
    "quality": 0.18,
    "taste_affinity": 0.20,
    "friend_affinity": 0.10,
    "similar_taste_affinity": 0.05,
    "sequence_fit": 0.10,
    "price_fit": 0.05,
    "distance_fit": 0.10,
}


def build_features(
    place: Any,
    request: FeatureContext | Any,
    *,
    taste_signals: Sequence[TasteSignal | Mapping[str, Any]] = (),
    friend_signals: Sequence[FriendSignal | Mapping[str, Any]] = (),
    similar_signals: Sequence[SimilarTasteSignal | Mapping[str, Any]] = (),
    facts: Any = None,
) -> list[FeatureValue]:
    """Build inspectable features without calling a model or a provider."""

    context = request if isinstance(request, FeatureContext) else _context(request)
    text = _place_text(place)
    features = [
        FeatureValue(
            name="semantic_match",
            raw_value=_token_overlap(context.query, text),
            normalized_value=_token_overlap(context.query, text),
            available=bool(context.query.strip()),
            explanation="matches requested terms" if context.query.strip() else "query unavailable",
        ),
        _quality_feature(place),
        _taste_feature(place, taste_signals, text),
        _friend_feature(place, friend_signals),
        _similar_feature(place, similar_signals),
        _sequence_feature(place, context.sequence_context),
        _price_feature(place, context),
        _distance_feature(place, context),
    ]
    # A fact set may carry a current hours value; availability is deliberately
    # observational and never converted into a hard pass here.
    hours = _fact(facts, "opening_hours")
    if hours is not None:
        known = bool(_get(hours, "known", False))
        features.append(
            FeatureValue(
                name="hours_evidence",
                raw_value=_get(hours, "confidence", None),
                normalized_value=float(_get(hours, "confidence", 0) or 0),
                available=known,
                explanation="current opening-hours evidence" if known else "opening hours unknown",
            )
        )
    return features


def score_features(
    features: Sequence[FeatureValue],
    *,
    weights: Mapping[str, float] | None = None,
) -> tuple[float, list[FeatureContribution]]:
    """Return a weighted score and per-feature contributions.

    Missing features are excluded from the denominator.  This prevents unknown
    price or hours data from being treated as a negative or zero-valued fact.
    """

    weights = dict(weights or DEFAULT_FEATURE_WEIGHTS)
    usable = [item for item in features if item.available and weights.get(item.name, 0) > 0]
    total_weight = sum(weights[item.name] for item in usable)
    if total_weight <= 0:
        return 0.0, []
    contributions = [
        FeatureContribution(
            name=item.name,
            raw_value=item.raw_value,
            normalized_value=item.normalized_value,
            weight=weights[item.name] / total_weight,
            contribution=item.normalized_value * weights[item.name] / total_weight,
            explanation=item.explanation,
        )
        for item in usable
    ]
    return max(0.0, min(1.0, sum(item.contribution for item in contributions))), contributions


def rank_places(
    places: Sequence[Any],
    request: FeatureContext | Any,
    *,
    taste_signals: Sequence[TasteSignal | Mapping[str, Any]] = (),
    friend_signals: Sequence[FriendSignal | Mapping[str, Any]] = (),
    similar_signals: Sequence[SimilarTasteSignal | Mapping[str, Any]] = (),
    facts_by_place: Mapping[str, Any] | None = None,
    weights: Mapping[str, float] | None = None,
) -> list[tuple[Any, float, list[FeatureContribution]]]:
    """Sort local candidates deterministically with retrieval-order tie breaks."""

    ranked: list[tuple[int, Any, float, list[FeatureContribution]]] = []
    for index, place in enumerate(places):
        place_id = _place_id(place)
        features = build_features(
            place,
            request,
            taste_signals=taste_signals,
            friend_signals=friend_signals,
            similar_signals=similar_signals,
            facts=(facts_by_place or {}).get(place_id),
        )
        score, contributions = score_features(features, weights=weights)
        ranked.append((index, place, score, contributions))
    ranked.sort(key=lambda item: (-item[2], item[0], _place_name(item[1]).casefold()))
    return [(place, score, contributions) for _, place, score, contributions in ranked]


def _context(value: Any) -> FeatureContext:
    budget = _get(value, "budget", None)
    return FeatureContext(
        query=str(_get(value, "query", "") or ""),
        categories=list(_get(value, "categories", []) or []),
        cuisines=list(_get(value, "cuisines", []) or []),
        sequence_context=list(_get(value, "sequence_context", []) or []),
        latitude=_get(value, "latitude", None),
        longitude=_get(value, "longitude", None),
        radius_m=_get(value, "radius_m", None),
        budget_currency=_get(budget, "currency", None),
        budget_expected=_decimal_float(
            _get(budget, "soft_limit", None)
            or _get(budget, "hard_limit", None)
            or _get(budget, "daily_soft_limit", None)
        ),
    )


def _quality_feature(place: Any) -> FeatureValue:
    rating = _get(place, "rating", None)
    reviews = _get(place, "review_count", None) or 0
    if rating is None:
        return FeatureValue(
            name="quality",
            normalized_value=0.5,
            raw_value=None,
            available=False,
            explanation="quality unavailable",
        )
    confidence = 1 - math.exp(-max(0, reviews) / 50) if reviews else 0.2
    value = max(0.0, min(1.0, ((float(rating) - 1) / 4) * 0.75 + confidence * 0.25))
    return FeatureValue(
        name="quality",
        raw_value=float(rating),
        normalized_value=value,
        explanation="rating and review volume",
    )


def _taste_feature(
    place: Any,
    signals: Sequence[TasteSignal | Mapping[str, Any]],
    text: str,
) -> FeatureValue:
    matched: list[float] = []
    for signal in signals:
        explicit = bool(_get(signal, "explicit", True))
        if not explicit:
            continue
        attribute = set(_tokens(str(_get(signal, "attribute", None) or _get(signal, "key", ""))))
        if attribute and attribute & set(_tokens(text)):
            value = _get(signal, "value", 0)
            try:
                numeric_value = float(value)
            except (TypeError, ValueError):
                continue
            matched.append(numeric_value * float(_get(signal, "confidence", 1)))
    if not matched:
        return FeatureValue(
            name="taste_affinity", normalized_value=0.5, explanation="no explicit taste match"
        )
    value = sum(matched) / len(matched)
    return FeatureValue(
        name="taste_affinity",
        raw_value=value,
        normalized_value=max(0.0, min(1.0, (value + 1) / 2)),
        explanation="explicit user taste evidence",
    )


def _friend_feature(
    place: Any, signals: Sequence[FriendSignal | Mapping[str, Any]]
) -> FeatureValue:
    place_id = _place_id(place)
    values: list[float] = []
    positive = {"liked", "saved", "visited", "recommended", "friend_used_recommendation"}
    negative = {"disliked", "replanned_away", "skipped", "recommendation_ignored"}
    for signal in signals:
        if str(_get(signal, "place_id", "")) != place_id:
            continue
        if not bool(_get(signal, "shared", False)) or not bool(_get(signal, "explicit", True)):
            continue
        direction = (
            1
            if str(_get(signal, "interaction", "")).casefold() in positive
            else -1
            if str(_get(signal, "interaction", "")).casefold() in negative
            else 0
        )
        if direction:
            values.append(direction * float(_get(signal, "relationship_strength", 1)))
    if not values:
        return FeatureValue(
            name="friend_affinity", normalized_value=0.5, explanation="no shared friend outcome"
        )
    value = max(-1.0, min(1.0, sum(values) / len(values)))
    return FeatureValue(
        name="friend_affinity",
        raw_value=value,
        normalized_value=(value + 1) / 2,
        explanation="explicitly shared friend outcome",
    )


def _similar_feature(
    place: Any, signals: Sequence[SimilarTasteSignal | Mapping[str, Any]]
) -> FeatureValue:
    values = [
        float(_get(signal, "score", None) or _get(signal, "taste_similarity", 0))
        for signal in signals
        if str(_get(signal, "place_id", "")) == _place_id(place)
    ]
    if not values:
        return FeatureValue(
            name="similar_taste_affinity",
            normalized_value=0.5,
            explanation="similar taste evidence unavailable",
        )
    value = max(0.0, min(1.0, sum(values) / len(values)))
    return FeatureValue(
        name="similar_taste_affinity",
        raw_value=value,
        normalized_value=value,
        explanation="derived similar taste evidence",
    )


def _sequence_feature(place: Any, sequence: Sequence[str]) -> FeatureValue:
    if not sequence:
        return FeatureValue(
            name="sequence_fit",
            normalized_value=0.5,
            available=False,
            explanation="sequence context unavailable",
        )
    categories = set(_tokens(" ".join(_as_list(_get(place, "categories", [])))))
    cuisines = set(_tokens(" ".join(_as_list(_get(place, "cuisines", [])))))
    context = set(_tokens(" ".join(sequence)))
    overlap = (
        len(context & (categories | cuisines)) / len(context | (categories | cuisines))
        if context and (categories or cuisines)
        else 0
    )
    return FeatureValue(
        name="sequence_fit",
        raw_value=overlap,
        normalized_value=overlap,
        explanation="fits recent place sequence",
    )


def _price_feature(place: Any, context: FeatureContext) -> FeatureValue:
    if context.budget_expected is None:
        return FeatureValue(
            name="price_fit",
            normalized_value=0.5,
            available=False,
            explanation="budget unavailable",
        )
    estimate = _get(place, "expected_cost", None)
    if estimate is None:
        estimate = _get(_get(place, "metadata", {}) or {}, "expected_cost", None)
    amount = _decimal_float(estimate)
    if amount is None or amount < 0:
        return FeatureValue(
            name="price_fit", normalized_value=0.5, available=False, explanation="cost unknown"
        )
    return FeatureValue(
        name="price_fit",
        raw_value=amount,
        normalized_value=max(0.0, min(1.0, 1 - amount / max(context.budget_expected, 1))),
        explanation="expected cost against budget",
    )


def _distance_feature(place: Any, context: FeatureContext) -> FeatureValue:
    latitude = _decimal_float(_get(place, "latitude", None))
    longitude = _decimal_float(_get(place, "longitude", None))
    if (
        context.latitude is None
        or context.longitude is None
        or latitude is None
        or longitude is None
    ):
        return FeatureValue(
            name="distance_fit",
            normalized_value=0.5,
            available=False,
            explanation="distance unavailable",
        )
    distance = _haversine_meters(context.latitude, context.longitude, latitude, longitude)
    radius = context.radius_m or 5_000
    value = max(0.0, min(1.0, 1 - distance / radius))
    return FeatureValue(
        name="distance_fit",
        raw_value=distance,
        normalized_value=value,
        explanation="distance from requested location",
    )


def _place_text(place: Any) -> str:
    parts = [
        _place_name(place),
        *_as_list(_get(place, "categories", [])),
        *_as_list(_get(place, "cuisines", [])),
        *_as_list(_get(place, "dietary_features", [])),
    ]
    return " ".join(str(item) for item in parts)


def _token_overlap(query: str, text: str) -> float:
    left, right = set(_tokens(query)), set(_tokens(text))
    return len(left & right) / len(left) if left else 0.0


def _tokens(value: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", value.casefold())


def _haversine_meters(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    radius = 6_371_000
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    delta_phi = math.radians(lat2 - lat1)
    delta_lambda = math.radians(lon2 - lon1)
    value = (
        math.sin(delta_phi / 2) ** 2
        + math.cos(phi1) * math.cos(phi2) * math.sin(delta_lambda / 2) ** 2
    )
    return radius * 2 * math.atan2(math.sqrt(value), math.sqrt(1 - value))


def _fact(facts: Any, name: str) -> Any:
    if facts is None:
        return None
    getter = getattr(facts, "get", None)
    if getter:
        return getter(name)
    if isinstance(facts, Mapping):
        return facts.get(name)
    return None


def _place_id(value: Any) -> str:
    return str(
        _get(value, "vayca_place_id", None)
        or _get(value, "canonical_place_id", None)
        or _get(value, "place_id", None)
        or _get(value, "id", "")
    )


def _place_name(value: Any) -> str:
    return str(_get(value, "name", None) or _get(value, "canonical_name", ""))


def _get(value: Any, key: str, default: Any = None) -> Any:
    if isinstance(value, Mapping):
        return value.get(key, default)
    return getattr(value, key, default)


def _as_list(value: Any) -> list[Any]:
    if value is None:
        return []
    if isinstance(value, str):
        return [value]
    return list(value) if isinstance(value, (list, tuple, set)) else [value]


def _decimal_float(value: Any) -> float | None:
    try:
        return float(value) if value is not None else None
    except (TypeError, ValueError):
        return None


__all__ = [
    "DEFAULT_FEATURE_WEIGHTS",
    "FeatureContext",
    "FriendSignal",
    "SimilarTasteSignal",
    "TasteSignal",
    "build_features",
    "rank_places",
    "score_features",
]
