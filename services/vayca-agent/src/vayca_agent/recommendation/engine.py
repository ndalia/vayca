"""Deterministic recommendation pipeline over normalized provider results."""

from __future__ import annotations

import math
import re
from collections import Counter
from collections.abc import Callable, Sequence
from time import perf_counter
from typing import Protocol

from .config import LoadedRecommendationPack
from .failures import FailureObservation, merge_observations, observation_from_exception
from .identity import PlaceResolver
from .intent import is_broad_sightseeing_request
from .models import (
    DetourPreference,
    FeatureContribution,
    FeatureValue,
    FilterDecision,
    LocationIntent,
    Place,
    RankedCandidate,
    RecommendationCandidate,
    RecommendationCandidateEvaluation,
    RecommendationReason,
    RecommendationRequest,
    RecommendationResult,
    RecommendationScore,
)
from .quality import assess_place, load_policy
from .route import PlaceRouteEstimate, annotate_route_context, itinerary_fit_score, route_fit_score

_STOP_WORDS = {
    "a",
    "an",
    "and",
    "for",
    "in",
    "me",
    "near",
    "of",
    "on",
    "the",
    "to",
    "with",
}


class Filter(Protocol):
    def __call__(
        self, request: RecommendationRequest, candidate: RecommendationCandidate
    ) -> FilterDecision: ...


class Feature(Protocol):
    def __call__(self, request: RecommendationRequest, place: Place) -> FeatureValue: ...


class ComponentRegistry:
    """Small named registry so packs can select components without provider coupling."""

    def __init__(self) -> None:
        self._components: dict[str, Callable] = {}

    def register(self, name: str, component: Callable) -> None:
        if name in self._components:
            raise ValueError(f"recommendation component already registered: {name}")
        self._components[name] = component

    def require(self, name: str) -> Callable:
        try:
            return self._components[name]
        except KeyError as exc:
            raise ValueError(f"unknown recommendation component: {name}") from exc

    def names(self) -> tuple[str, ...]:
        return tuple(sorted(self._components))


def _tokens(value: str) -> set[str]:
    return {
        token
        for token in re.findall(r"[a-z0-9]+", value.lower())
        if len(token) > 1 and token not in _STOP_WORDS
    }


def _filter_entity_type(
    request: RecommendationRequest, candidate: RecommendationCandidate
) -> FilterDecision:
    if request.entity_type in {"activity", "any"} and (
        request.sightseeing or is_broad_sightseeing_request(request.query)
    ):
        generic_types = {
            "airport",
            "airport_terminal",
            "bus_station",
            "car_rental",
            "travel_agency",
            "train_station",
            "transit_station",
        }
        place_text = " ".join((candidate.place.name, *candidate.place.categories)).casefold()
        has_generic_category = generic_types.intersection(
            value.casefold() for value in candidate.place.categories
        )
        has_generic_name = re.search(
            r"\b(?:pub crawl|bar crawl|airport transfer|shuttle service|travel hub)\b",
            place_text,
        )
        if has_generic_category or has_generic_name:
            return FilterDecision(passed=False, reason="generic_transport")
    if (
        request.sightseeing
        and request.sightseeing.include_meals
        and candidate.place.entity_type == "restaurant"
    ):
        return FilterDecision(passed=True)
    if request.entity_type in {"any", candidate.place.entity_type}:
        return FilterDecision(passed=True)
    return FilterDecision(passed=False, reason="entity_type")


def _filter_dietary(
    request: RecommendationRequest, candidate: RecommendationCandidate
) -> FilterDecision:
    if request.sightseeing:
        if candidate.place.entity_type != "restaurant":
            return FilterDecision(passed=True)
        from .intent import parse_recommendation_query

        _, constraints = parse_recommendation_query(request.sightseeing.food_preferences)
        required = {value.lower() for value in request.constraints.dietary_required}
        required.update(value.lower() for value in constraints.dietary_required)
    else:
        required = {value.lower() for value in request.constraints.dietary_required}
    if not required:
        return FilterDecision(passed=True)
    available = {value.lower() for value in candidate.place.dietary_features}
    if (
        request.sightseeing
        and request.sightseeing.vegetarian_scope == "strict"
        and required.intersection({"vegetarian", "vegan"})
        and candidate.place.metadata.get("strict_vegetarian") is not True
    ):
        return FilterDecision(passed=False, reason="strict_vegetarian_required")
    if required.issubset(available):
        return FilterDecision(passed=True)
    return FilterDecision(passed=False, reason="dietary_required")


def _filter_price(
    request: RecommendationRequest, candidate: RecommendationCandidate
) -> FilterDecision:
    maximum = request.constraints.price_max
    price = candidate.place.price_level
    if maximum is None or price is None or price <= maximum:
        return FilterDecision(passed=True)
    return FilterDecision(passed=False, reason="price_max")


def _filter_open_at(
    request: RecommendationRequest, candidate: RecommendationCandidate
) -> FilterDecision:
    open_at = request.constraints.open_at
    state = candidate.place.opening_hours.get("open_at")
    if open_at is None or state is not False:
        return FilterDecision(passed=True)
    return FilterDecision(passed=False, reason="open_at")


def _filter_itinerary_window(
    request: RecommendationRequest, candidate: RecommendationCandidate
) -> FilterDecision:
    available = request.context.available_minutes
    duration = candidate.place.metadata.get("expected_duration_minutes")
    if available is not None and isinstance(duration, (int, float)):
        if not duration <= available:
            return FilterDecision(passed=False, reason="itinerary_window")
    maximum = request.constraints.max_travel_minutes
    if maximum is None:
        return FilterDecision(passed=True)
    travel_minutes = candidate.place.metadata.get("travel_minutes")
    if isinstance(travel_minutes, bool) or not isinstance(travel_minutes, (int, float)):
        return FilterDecision(passed=False, reason="travel_time_unverified")
    try:
        travel_minutes = float(travel_minutes)
    except (TypeError, ValueError, OverflowError):
        return FilterDecision(passed=False, reason="travel_time_unverified")
    if not math.isfinite(travel_minutes) or travel_minutes < 0:
        return FilterDecision(passed=False, reason="travel_time_unverified")
    if candidate.place.metadata.get("travel_time_verified") is not True:
        return FilterDecision(passed=False, reason="travel_time_unverified")
    if travel_minutes > maximum:
        return FilterDecision(passed=False, reason="max_travel_minutes")
    return FilterDecision(passed=True)


def _semantic_match(request: RecommendationRequest, place: Place) -> FeatureValue:
    intent = request.intent.raw_query if request.intent else request.query
    query_tokens = _tokens(f"{intent} {' '.join(request.intent.terms if request.intent else [])}")
    candidate_tokens = _tokens(
        " ".join(
            [
                place.name,
                place.description,
                *place.categories,
                *place.cuisines,
            ]
        )
    )
    if not query_tokens:
        return FeatureValue(name="semantic_match", raw_value=None, normalized_value=0.5)
    overlap = len(query_tokens & candidate_tokens) / len(query_tokens)
    return FeatureValue(
        name="semantic_match",
        raw_value=overlap,
        normalized_value=min(overlap, 1),
        explanation=("matches the request" if overlap else "limited text match"),
    )


def _quality(request: RecommendationRequest, place: Place) -> FeatureValue:
    if place.rating is None:
        return FeatureValue(name="quality", raw_value=None, normalized_value=0.5)
    rating = place.rating / 5
    review_confidence = min(math.log1p(place.review_count or 0) / 10, 1)
    score = rating * 0.8 + review_confidence * 0.2
    return FeatureValue(
        name="quality",
        raw_value=place.rating,
        normalized_value=score,
        explanation=f"rated {place.rating:g}/5",
    )


def _price_fit(request: RecommendationRequest, place: Place) -> FeatureValue:
    maximum = request.constraints.price_max
    if maximum is None or place.price_level is None:
        return FeatureValue(name="price_fit", raw_value=None, normalized_value=0.5)
    score = 1.0 if place.price_level <= maximum else 0.0
    return FeatureValue(
        name="price_fit",
        raw_value=float(place.price_level),
        normalized_value=score,
        explanation="within the requested price range" if score else "above the price range",
    )


def _haversine_km(
    first_lat: float, first_lon: float, second_lat: float, second_lon: float
) -> float:
    radius = 6_371.0
    lat_delta = math.radians(second_lat - first_lat)
    lon_delta = math.radians(second_lon - first_lon)
    first = math.radians(first_lat)
    second = math.radians(second_lat)
    value = (
        math.sin(lat_delta / 2) ** 2
        + math.cos(first) * math.cos(second) * math.sin(lon_delta / 2) ** 2
    )
    return radius * 2 * math.atan2(math.sqrt(value), math.sqrt(1 - value))


def _distance_fit(request: RecommendationRequest, place: Place) -> FeatureValue:
    travel_minutes = place.metadata.get("travel_minutes")
    maximum = request.constraints.max_travel_minutes
    if isinstance(travel_minutes, (int, float)) and maximum is not None and maximum > 0:
        score = max(0.0, 1 - float(travel_minutes) / maximum)
        return FeatureValue(
            name="distance_fit",
            raw_value=float(travel_minutes),
            normalized_value=score,
            explanation=f"about {float(travel_minutes):g} minutes away",
        )
    context = request.context
    if (
        context.current_latitude is None
        or context.current_longitude is None
        or place.latitude is None
        or place.longitude is None
    ):
        return FeatureValue(name="distance_fit", raw_value=None, normalized_value=0.5)
    distance = _haversine_km(
        context.current_latitude,
        context.current_longitude,
        place.latitude,
        place.longitude,
    )
    return FeatureValue(
        name="distance_fit",
        raw_value=distance,
        normalized_value=max(0.0, 1 - min(distance / 20, 1)),
        explanation=f"about {distance:.1f} km away",
    )


def _novelty(request: RecommendationRequest, place: Place) -> FeatureValue:
    recent = {
        value.lower()
        for value in (*request.context.recent_categories, *request.context.recent_cuisines)
    }
    repeated = recent.intersection(value.lower() for value in (*place.categories, *place.cuisines))
    return FeatureValue(
        name="novelty",
        raw_value=1.0 if not repeated else 0.0,
        normalized_value=0.8 if not repeated else 0.2,
        explanation="adds variety to recent plans" if not repeated else "similar to a recent plan",
    )


def _weather_fit(request: RecommendationRequest, place: Place) -> FeatureValue:
    condition = (request.context.weather_condition or "").lower()
    outdoor = bool(place.metadata.get("outdoor"))
    if not condition or not outdoor:
        return FeatureValue(name="weather_fit", raw_value=None, normalized_value=0.5)
    poor = any(word in condition for word in ("rain", "storm", "snow", "cold"))
    score = 0.15 if poor else 0.9
    return FeatureValue(
        name="weather_fit",
        raw_value=score,
        normalized_value=score,
        explanation="weather favors outdoor plans" if not poor else "weather may be poor outdoors",
    )


class WeightedRuleRanker:
    """Explainable weighted ranker; learned ranking can replace this registry entry later."""

    def __init__(self, features: ComponentRegistry) -> None:
        self.features = features

    def rank(
        self,
        request: RecommendationRequest,
        candidates: Sequence[RecommendationCandidate],
        pack: LoadedRecommendationPack,
    ) -> tuple[RankedCandidate, ...]:
        total_weight = sum(pack.ranking.weights.values()) or 1
        ranked: list[RankedCandidate] = []
        for candidate in candidates:
            contributions: list[FeatureContribution] = []
            for name in pack.features:
                feature = self.features.require(name)(request, candidate.place)
                weight = pack.ranking.weights.get(name, 0.0)
                contributions.append(
                    FeatureContribution(
                        name=name,
                        raw_value=feature.raw_value,
                        normalized_value=feature.normalized_value,
                        weight=weight,
                        contribution=feature.normalized_value * weight,
                        explanation=feature.explanation,
                    )
                )
            contributions.sort(key=lambda item: item.contribution, reverse=True)
            score = sum(item.contribution for item in contributions) / total_weight
            reasons = [item.explanation for item in contributions if item.explanation][:3]
            ranked.append(
                RankedCandidate(
                    place=candidate.place,
                    score=score,
                    retrieval_position=candidate.retrieval_position,
                    contributions=contributions,
                    reasons=reasons,
                )
            )
        return tuple(
            sorted(
                ranked,
                key=lambda item: (-item.score, item.retrieval_position, item.place.name.lower()),
            )
        )


class RecommendationEngine:
    def __init__(self, filters: ComponentRegistry, features: ComponentRegistry) -> None:
        self.filters = filters
        self.features = features
        self.rankers = {"weighted_v1": WeightedRuleRanker(features)}

    def rank(
        self,
        request: RecommendationRequest,
        candidates: Sequence[RecommendationCandidate],
        pack: LoadedRecommendationPack,
    ) -> RecommendationResult:
        policy = load_policy(request.policy)
        if request.mode.value == "DISCOVERY" and not policy.allow_discovery:
            policy = policy.model_copy(update={"allow_discovery": True})
        retrieved_count = len(candidates)
        kept: list[RecommendationCandidate] = []
        outcomes: list[tuple[RecommendationCandidate, bool, str | None]] = []
        reasons: Counter[str] = Counter()
        seen: set[tuple[str, str]] = set()
        assessments = {}
        resolver = PlaceResolver()
        canonical_representatives: list[Place] = []
        comparable_places = [candidate.place for candidate in candidates]
        for candidate in candidates:
            identity = (candidate.place.provider, candidate.place.provider_id or candidate.place.id)
            if identity in seen:
                reasons["duplicate"] += 1
                outcomes.append((candidate, False, "duplicate"))
                continue
            seen.add(identity)
            decision = FilterDecision(passed=True)
            for name in pack.filters:
                decision = self.filters.require(name)(request, candidate)
                if not decision.passed:
                    break
            if not decision.passed:
                reasons[decision.reason or "filtered"] += 1
                outcomes.append((candidate, False, decision.reason or "filtered"))
                continue
            duplicate_match = None
            for representative in canonical_representatives:
                match = resolver.score(candidate.place, representative)
                if match.score >= 0.8:
                    duplicate_match = match
                    break
            if duplicate_match is not None and not duplicate_match.ambiguous:
                reasons["duplicate_canonical"] += 1
                outcomes.append((candidate, False, "duplicate_canonical"))
                continue
            canonical_representatives.append(candidate.place)
            assessment = assess_place(candidate.place, comparable_places, policy=policy)
            assessments[identity] = assessment
            if not assessment.eligible:
                reason = (
                    assessment.rejection_reasons[0]
                    if assessment.rejection_reasons
                    else "insufficient_evidence"
                )
                reasons[reason] += 1
                outcomes.append((candidate, False, reason))
                continue
            kept.append(candidate)
            outcomes.append((candidate, True, None))
        ranker = self.rankers.get(pack.ranking_strategy)
        if ranker is None:
            raise ValueError(f"unknown ranking strategy: {pack.ranking_strategy}")
        ranked = ranker.rank(request, kept, pack)
        profile_id, weights = _score_weights(request, policy)
        adjusted = []
        for item in ranked:
            identity = (item.place.provider, item.place.provider_id or item.place.id)
            assessment = assessments[identity]
            route_score = route_fit_score(request, item.place)
            itinerary_score = itinerary_fit_score(request, item.place)
            score = (
                item.score * weights["base"]
                + assessment.global_quality_score * weights["quality"]
                + route_score * weights["route"]
                + itinerary_score * weights["itinerary"]
            )
            contributions = [
                *item.contributions,
                FeatureContribution(
                    name="global_quality",
                    raw_value=assessment.global_quality_score,
                    normalized_value=assessment.global_quality_score,
                    weight=weights["quality"],
                    contribution=assessment.global_quality_score * weights["quality"],
                    explanation=f"{assessment.tier.value.lower()} evidence",
                ),
                FeatureContribution(
                    name="route_fit",
                    raw_value=route_score,
                    normalized_value=route_score,
                    weight=weights["route"],
                    contribution=route_score * weights["route"],
                    explanation=(
                        f"adds about {item.place.metadata['detour_minutes']:g} minutes"
                        if isinstance(item.place.metadata.get("detour_minutes"), (int, float))
                        else "route fit not measured"
                    ),
                ),
                FeatureContribution(
                    name="itinerary_fit",
                    raw_value=itinerary_score,
                    normalized_value=itinerary_score,
                    weight=weights["itinerary"],
                    contribution=itinerary_score * weights["itinerary"],
                    explanation="fits the available itinerary window",
                ),
            ]
            grounded_reasons = [
                RecommendationReason(
                    type="QUALITY_TIER",
                    signal=assessment.tier.value,
                    strength=assessment.global_quality_score,
                    source="recommendation_policy",
                ),
                *(
                    [
                        RecommendationReason(
                            type="ROUTE_FIT",
                            signal=f"detour_minutes={item.place.metadata['detour_minutes']:g}",
                            strength=route_score,
                            source="routing_provider",
                        )
                    ]
                    if isinstance(item.place.metadata.get("detour_minutes"), (int, float))
                    else []
                ),
                RecommendationReason(
                    type="ITINERARY_FIT",
                    signal=f"score={itinerary_score:.2f}",
                    strength=itinerary_score,
                    source="itinerary_context",
                ),
            ]
            novelty = _contribution_value(item.contributions, "novelty")
            distance = _contribution_value(item.contributions, "distance_fit")
            availability = _contribution_value(item.contributions, "itinerary_fit")
            destination_worthiness = (
                assessment.global_quality_score
                if request.context.detour_preference is DetourPreference.DESTINATION_WORTHY
                else 0.5
            )
            backtracking_penalty = max(
                0.0,
                min(1.0, float(item.place.metadata.get("backtracking_penalty", 0) or 0)),
            )
            adjusted.append(
                item.model_copy(
                    update={
                        "score": score,
                        "contributions": contributions,
                        "reasons": [
                            *item.reasons,
                            f"{assessment.tier.value.title()} confidence",
                        ][:10],
                        "assessment": assessment,
                        "route_fit_score": route_score,
                        "itinerary_fit_score": itinerary_score,
                        "detour_minutes": item.place.metadata.get("detour_minutes")
                        if isinstance(item.place.metadata.get("detour_minutes"), (int, float))
                        else None,
                        "score_breakdown": RecommendationScore(
                            global_quality=assessment.global_quality_score,
                            quality_confidence=assessment.recommendation_confidence,
                            context_relevance=item.score,
                            novelty=novelty,
                            distance=distance,
                            availability=availability,
                            destination_worthiness=destination_worthiness,
                            itinerary_fit=itinerary_score,
                            route_fit=route_score,
                            detour_penalty=max(0.0, 1 - route_score),
                            backtracking_penalty=backtracking_penalty,
                            final=score,
                        ),
                        "recommendation_reasons": grounded_reasons,
                    }
                )
            )
        max_dining = None
        if request.sightseeing and request.sightseeing.include_meals:
            # Keep enough sourced meal alternatives for the trip without letting them crowd out
            # the activity set that the day planner needs.
            max_dining = max(
                request.planning_days * len(request.sightseeing.meal_slots) + 1
                if request.planning_days is not None
                else request.limit // (request.sightseeing.stops_per_day + 1) // 2 + 1,
                1,
            )
        legs = request.sightseeing.destination_legs if request.sightseeing else []
        # Keep a share of the result budget for each requested city.
        ranked = tuple(
            candidate
            for leg_index in range(len(legs) or 1)
            for candidate in _diversify(
                [
                    item
                    for item in adjusted
                    if not legs or item.place.metadata.get("destination_leg_index") == leg_index
                ],
                request.limit // len(legs) + (leg_index < request.limit % len(legs))
                if legs
                else request.limit,
                policy,
                max_dining=max(1, max_dining // len(legs))
                if legs and max_dining is not None
                else max_dining,
                require_day_trip=bool(
                    request.sightseeing
                    and request.sightseeing.day_trip_preference == "include_day_trips"
                ),
            )
        )
        ranked_by_identity = {
            (item.place.provider, item.place.provider_id or item.place.id): (position, item)
            for position, item in enumerate(ranked, 1)
        }
        evaluations = []
        for candidate, passed, filter_reason in outcomes:
            identity = (candidate.place.provider, candidate.place.provider_id or candidate.place.id)
            rank_position, ranked_candidate = (
                ranked_by_identity.get(identity, (None, None)) if passed else (None, None)
            )
            evaluations.append(
                RecommendationCandidateEvaluation(
                    place=candidate.place,
                    retrieval_position=candidate.retrieval_position,
                    passed_filters=passed,
                    filter_reason=filter_reason,
                    rank_position=rank_position,
                    score=ranked_candidate.score if ranked_candidate else None,
                    contributions=ranked_candidate.contributions if ranked_candidate else [],
                    reasons=ranked_candidate.reasons if ranked_candidate else [],
                    assessment=assessments.get(identity),
                )
            )
        tier_counts = Counter(item.assessment.tier.value for item in ranked if item.assessment)
        return RecommendationResult(
            request_id=request.request_id,
            pack_id=pack.id,
            pack_version=pack.version,
            ranking_strategy=pack.ranking_strategy,
            ranking_version=pack.ranking.version,
            retrieved_count=retrieved_count,
            filtered_count=retrieved_count - len(kept),
            filter_reasons=dict(reasons),
            candidate_evaluations=evaluations,
            results=list(ranked),
            policy=policy.id,
            requested_count=request.limit,
            returned_count=len(ranked),
            tier_counts=dict(tier_counts),
            policy_version=policy.version,
            ranking_profile=profile_id,
        )

    async def recommend(
        self,
        provider,
        request: RecommendationRequest,
        pack: LoadedRecommendationPack,
        *,
        routing_provider=None,
    ) -> RecommendationResult:
        started = perf_counter()
        observations = list(getattr(provider, "last_failure_observations", ()))
        try:
            raw = await provider.search(
                request,
                limit=min(
                    180 if request.sightseeing else 100,
                    max(request.limit * 10, 20),
                ),
            )
        except Exception as exc:
            observations = merge_observations(
                observations,
                getattr(provider, "last_failure_observations", ()),
                getattr(exc, "observation", None),
                observation_from_exception(
                    exc,
                    provider=getattr(provider, "name", "unknown"),
                    operation="places_search",
                    stage="provider",
                ),
            )
            setattr(exc, "_vayca_failure_observations", observations)
            raise
        observations = merge_observations(
            observations, getattr(provider, "last_failure_observations", ())
        )
        provider_calls = int(getattr(provider, "last_search_provider_calls", 1))
        provider_cache_hit = bool(getattr(provider, "last_search_cache_hit", False))
        provider_failures = int(getattr(provider, "last_search_provider_failures", 0))
        if routing_provider is not None:
            if hasattr(routing_provider, "last_failure_observations"):
                routing_provider.last_failure_observations = []
            raw, route_calls, route_failures, route_observations = await _route_annotated_places(
                raw,
                request,
                routing_provider,
                max_provider_calls=request.provider_call_budget - provider_calls,
            )
            provider_calls += route_calls
            provider_failures += route_failures
            observations = merge_observations(
                observations,
                route_observations,
                getattr(routing_provider, "last_failure_observations", ()),
            )
        candidates = [
            RecommendationCandidate(place=place, retrieval_position=index)
            for index, place in enumerate(raw, 1)
        ]
        result = self.rank(request, candidates, pack)
        evidence_provider = getattr(provider, "evidence", None)
        if evidence_provider is not None:
            evidence_by_identity = {}
            for evaluation in result.candidate_evaluations:
                identity = (
                    evaluation.place.provider,
                    evaluation.place.provider_id or evaluation.place.id,
                )
                evidence_by_identity[identity] = list(await evidence_provider(evaluation.place))
            result = result.model_copy(
                update={
                    "candidate_evaluations": [
                        evaluation.model_copy(
                            update={
                                "evidence": evidence_by_identity.get(
                                    (
                                        evaluation.place.provider,
                                        evaluation.place.provider_id or evaluation.place.id,
                                    ),
                                    [],
                                )
                            }
                        )
                        for evaluation in result.candidate_evaluations
                    ]
                }
            )
        return result.model_copy(
            update={
                "provider_calls": provider_calls,
                "provider_failures": provider_failures,
                "provider_latency_ms": round((perf_counter() - started) * 1000),
                "provider_cache_hit": provider_cache_hit,
                "provider_estimated_cost": float(
                    getattr(provider, "estimated_cost_per_call", 0.0) * provider_calls
                ),
                "failure_observations": observations,
            }
        )


async def _route_annotated_places(
    places, request: RecommendationRequest, routing_provider, *, max_provider_calls: int
):
    context = request.context
    origin = context.route_origin or context.current_location
    if request.constraints.max_travel_minutes is not None:
        if not origin or max_provider_calls < 1:
            return places, 0, 0, []
        travel_mode = context.travel_mode or "walking"
        provider_calls = 0
        provider_failures = 0
        observations: list[FailureObservation] = []
        route_results = {}
        for place in places[: min(20, max_provider_calls)]:
            provider_calls += 1
            try:
                route = await routing_provider.route(
                    origin,
                    place.address or place.name,
                    travel_mode=travel_mode,
                )
            except Exception as exc:
                provider_failures += 1
                observations.append(
                    observation_from_exception(
                        exc,
                        provider=getattr(routing_provider, "name", "routing"),
                        operation="route",
                        stage="routing",
                        safe_context={"route_kind": "point_to_point"},
                    )
                )
                continue
            route_results[place.id] = route
        annotated = []
        for place in places:
            route = route_results.get(place.id)
            metadata = {
                **place.metadata,
                "travel_minutes": getattr(route, "duration_minutes", None),
                "travel_time_source": getattr(route, "source", None)
                or getattr(routing_provider, "name", "unknown"),
                "travel_time_verified": (
                    getattr(routing_provider, "verified", False) is True
                    and getattr(route, "verified", False) is True
                ),
            }
            annotated.append(place.model_copy(update={"metadata": metadata}))
        return annotated, provider_calls, provider_failures, merge_observations(observations)
    if not context.route_origin or not context.route_destination:
        return places, 0, 0, []
    route_intents = {
        LocationIntent.ALONG_ROUTE,
        LocationIntent.BETWEEN_STOPS,
        LocationIntent.NEAR_NEXT_ITINERARY_STOP,
        LocationIntent.WITHIN_ITINERARY_GAP,
    }
    if (
        context.location_intent not in route_intents
        and context.detour_preference.value == "UNKNOWN"
    ):
        return places, 0, 0, []
    if max_provider_calls < 1:
        return places, 0, 0, []
    travel_mode = context.travel_mode or "walking"
    provider_calls = 1
    provider_failures = 0
    observations: list[FailureObservation] = []
    try:
        baseline = await routing_provider.route(
            context.route_origin,
            context.route_destination,
            travel_mode=travel_mode,
        )
    except Exception as exc:
        observations.append(
            observation_from_exception(
                exc,
                provider=getattr(routing_provider, "name", "routing"),
                operation="route",
                stage="routing",
                safe_context={"route_kind": "baseline"},
            )
        )
        return places, provider_calls, 1, merge_observations(observations)
    estimates: list[PlaceRouteEstimate] = []
    # ponytail: cap map calls to the first 20 candidates; add batching only when quotas require it.
    route_budget = min(20, max_provider_calls - 1)
    for place in places[: route_budget // 2]:
        provider_calls += 2
        try:
            estimate = await routing_provider.route_via(
                context.route_origin,
                place,
                context.route_destination,
                travel_mode=travel_mode,
            )
        except Exception as exc:
            provider_failures += 1
            observations.append(
                observation_from_exception(
                    exc,
                    provider=getattr(routing_provider, "name", "routing"),
                    operation="route_via",
                    stage="routing",
                    safe_context={"route_kind": "via_place"},
                )
            )
            continue
        if estimate.with_place_minutes is not None:
            detour = max(0.0, estimate.with_place_minutes - baseline.duration_minutes)
            tolerance = {
                "MINIMIZE_DETOURS": 5,
                "SMALL_DETOURS_OK": 15,
                "DESTINATION_WORTHY": 30,
                "UNKNOWN": 15,
            }[context.detour_preference.value]
            estimate = estimate.model_copy(
                update={
                    "baseline_minutes": baseline.duration_minutes,
                    "detour_minutes": detour,
                    "route_fit_score": max(0.0, min(1.0, 1 - detour / tolerance)),
                }
            )
        estimates.append(estimate)
    return (
        annotate_route_context(places, estimates),
        provider_calls,
        provider_failures,
        merge_observations(observations),
    )


def _diversify(
    items,
    limit: int,
    policy,
    *,
    max_dining=None,
    require_day_trip=False,
) -> tuple[RankedCandidate, ...]:
    """Avoid near-identical options without admitting a materially weaker place."""

    ordered = sorted(
        items,
        key=lambda item: (-item.score, item.retrieval_position, item.place.name.lower()),
    )
    settings = policy.diversification
    if (
        max_dining is None
        and not require_day_trip
        and (not bool(settings.get("enabled", True)) or len(ordered) <= limit)
    ):
        return tuple(ordered[:limit])
    floor = max(0.0, float(settings.get("quality_floor", 0.12)))
    selected: list[RankedCandidate] = []
    used: set[str] = set()
    dining_count = 0
    day_trip_selected = False
    while ordered and len(selected) < limit:
        best_score = ordered[0].score
        eligible = [item for item in ordered if item.score >= best_score - floor]
        candidate = (
            next(
                (item for item in ordered if item.place.metadata.get("day_trip") is True),
                None,
            )
            if require_day_trip and not day_trip_selected
            else None
        )
        candidate = candidate or next(
            (
                item
                for item in eligible
                if (
                    max_dining is None
                    or item.place.entity_type != "restaurant"
                    or dining_count < max_dining
                )
                and not _place_group(item.place).intersection(used)
            ),
            None,
        )
        candidate = candidate or next(
            (
                item
                for item in eligible
                if max_dining is None
                or item.place.entity_type != "restaurant"
                or dining_count < max_dining
            ),
            None,
        )
        if candidate is None and max_dining is not None:
            # Preserve activity coverage when the next activity is below the quality floor.
            candidate = next(
                (item for item in ordered if item.place.entity_type != "restaurant"), None
            )
        candidate = candidate or eligible[0]
        selected.append(candidate)
        dining_count += candidate.place.entity_type == "restaurant"
        day_trip_selected = day_trip_selected or candidate.place.metadata.get("day_trip") is True
        used.update(_place_group(candidate.place))
        ordered.remove(candidate)
    return tuple(selected)


def _place_group(place: Place) -> set[str]:
    values = place.cuisines[:2] or place.categories[:2]
    return {value.casefold().strip() for value in values if value.strip()}


def _contribution_value(contributions: Sequence[FeatureContribution], name: str) -> float:
    for contribution in contributions:
        if contribution.name == name:
            return contribution.normalized_value
    return 0.5


def _score_weights(request: RecommendationRequest, policy):
    base = {
        "base": 0.45,
        "quality": 0.40,
        "route": 0.10,
        "itinerary": 0.05,
        **policy.score_weights,
    }
    profile_id = "default"
    query = request.query.casefold()
    profiles = sorted(
        policy.intent_profiles,
        key=lambda profile: max((len(term) for term in profile.terms), default=0),
        reverse=True,
    )
    for profile in profiles:
        if any(term.casefold() in query for term in profile.terms):
            profile_id = profile.id
            base.update(profile.weights)
            break
    if (
        request.context.location_intent
        in {
            LocationIntent.ALONG_ROUTE,
            LocationIntent.BETWEEN_STOPS,
            LocationIntent.WITHIN_ITINERARY_GAP,
        }
        and profile_id == "default"
    ):
        route_profile = next((profile for profile in profiles if profile.id == "along_route"), None)
        if route_profile is not None:
            profile_id = route_profile.id
            base.update(route_profile.weights)
    keys = ("base", "quality", "route", "itinerary")
    total = sum(max(0.0, float(base.get(key, 0))) for key in keys) or 1.0
    return profile_id, {key: max(0.0, float(base.get(key, 0))) / total for key in keys}


def default_engine() -> RecommendationEngine:
    filters = ComponentRegistry()
    for name, filter_component in {
        "entity_type": _filter_entity_type,
        "dietary_required": _filter_dietary,
        "price_max": _filter_price,
        "open_at": _filter_open_at,
        "itinerary_window": _filter_itinerary_window,
    }.items():
        filters.register(name, filter_component)
    features = ComponentRegistry()
    for name, feature_component in {
        "semantic_match": _semantic_match,
        "quality": _quality,
        "price_fit": _price_fit,
        "distance_fit": _distance_fit,
        "novelty": _novelty,
        "weather_fit": _weather_fit,
    }.items():
        features.register(name, feature_component)
    return RecommendationEngine(filters, features)
