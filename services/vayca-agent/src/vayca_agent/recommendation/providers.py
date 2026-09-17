"""Provider-neutral place retrieval adapters."""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from time import monotonic
from typing import Protocol

import httpx

from vayca_agent.domain.providers import SearchResult
from vayca_agent.providers.base import SearchProvider

from .failures import (
    FailureAttributionError,
    FailureObservation,
    destination_observation,
    observation_from_exception,
)
from .freshness import evidence_expires_at
from .geography import destination_name, expanded_bounds, inside_bounds, normalized
from .intent import is_broad_sightseeing_request
from .models import (
    LocationIntent,
    Place,
    ProviderEvidence,
    RecommendationCandidate,
    RecommendationRequest,
)
from .route import PlaceRouteEstimate, RouteEstimate


class PlaceProvider(Protocol):
    """The engine only depends on normalized place data, never a provider SDK."""

    name: str

    async def search(self, request: RecommendationRequest, *, limit: int) -> Sequence[Place]:
        """Return normalized candidates; provider facts remain in place metadata."""

    async def details(self, place: Place) -> Place:
        """Refresh one normalized candidate when a provider supports details."""


class EvidenceProvider(Protocol):
    name: str

    async def evidence(self, place: Place) -> Sequence[ProviderEvidence]:
        """Return fresh, provider-scoped observations for one candidate."""


class EditorialProvider(Protocol):
    name: str

    async def evidence(self, place: Place) -> Sequence[ProviderEvidence]:
        """Return structured editorial/curation facts with source provenance."""


class AvailabilityProvider(Protocol):
    name: str

    async def availability(self, place: Place, *, at) -> Mapping[str, object]:
        """Return current availability facts without turning them into bookings."""


class PersonalizationProvider(Protocol):
    name: str

    async def signals(self, request: RecommendationRequest, places: Sequence[Place]):
        """Return user/cohort/social signals scoped to the authenticated request."""


class SearchProviderPlaceAdapter:
    """Adapt VAYCA's existing bounded SearchProvider to the place seam."""

    name = "search"

    def __init__(self, provider: SearchProvider) -> None:
        self.provider = provider

    async def search(self, request: RecommendationRequest, *, limit: int) -> list[Place]:
        query = _provider_query(request)
        results = await self.provider.search(query, limit=limit)
        return [
            self._place(result, request.entity_type, index)
            for index, result in enumerate(results, 1)
        ]

    async def details(self, place: Place) -> Place:
        return place

    async def evidence(self, place: Place) -> list[ProviderEvidence]:
        """Expose short-lived derived evidence without retaining raw provider payloads."""

        observed_at = datetime.now(UTC)
        return [
            ProviderEvidence(
                source_type="place_provider",
                source_name=self.name,
                signal_type="EXISTENCE",
                value=True,
                normalized_value=float(place.metadata.get("existence_confidence", 0.95)),
                observed_at=observed_at,
                expires_at=evidence_expires_at(
                    self.name, "EXISTENCE", place.entity_type, observed_at
                ),
                reliability_weight=0.8,
            )
        ]

    def _place(self, result: SearchResult, entity_type: str, position: int) -> Place:
        metadata = dict(result.metadata)
        metadata.setdefault(
            "evidence_expires_at",
            evidence_expires_at(self.name, "EXISTENCE", entity_type, datetime.now(UTC)).isoformat(),
        )
        return Place(
            id=f"{self.name}:{result.url}",
            entity_type=entity_type,
            provider=self.name,
            provider_id=result.url,
            name=result.title,
            address=_text(metadata.get("address")),
            latitude=_number(metadata.get("latitude"), -90, 90),
            longitude=_number(metadata.get("longitude"), -180, 180),
            categories=_texts(metadata.get("categories")),
            cuisines=_texts(metadata.get("cuisines")),
            price_level=_integer(metadata.get("price_level"), 1, 4),
            rating=_number(metadata.get("rating"), 0, 5),
            review_count=_integer(metadata.get("review_count"), 0, None),
            dietary_features=_texts(metadata.get("dietary_features")),
            website=result.url,
            description=result.snippet,
            metadata={"retrieval_position": position, **metadata},
        )


class OverturePlaceProvider:
    """Discovery adapter for an Overture-compatible POI endpoint.

    Overture supplies existence and location facts only. Quality evidence is
    deliberately left unset until a separate enrichment provider contributes it.
    """

    name = "overture"

    def __init__(
        self,
        base_url: str,
        *,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        if not base_url.strip():
            raise ValueError("Overture base URL is required")
        self._base_url = base_url.rstrip("/")
        self._client = client or httpx.AsyncClient(timeout=15)
        self._owns_client = client is None
        self.last_failure_observations: list[FailureObservation] = []

    async def search(self, request: RecommendationRequest, *, limit: int) -> list[Place]:
        self.last_failure_observations = []
        try:
            response = await self._client.get(
                self._base_url,
                params={
                    "q": _provider_query(request),
                    "limit": min(max(limit, 1), 100),
                },
            )
            response.raise_for_status()
            payload = response.json()
            values = payload.get("features") if isinstance(payload, dict) else None
            if values is None and isinstance(payload, dict):
                values = payload.get("places") or payload.get("results")
            if not isinstance(values, list):
                raise ValueError("Overture response did not include places")
            entity_type = (
                "restaurant" if request.entity_type == "restaurant" else request.entity_type
            )
            return [
                place
                for place in (
                    self._normalize(value, entity_type, index)
                    for index, value in enumerate(values, 1)
                )
                if place is not None
            ]
        except Exception as exc:
            self.last_failure_observations.append(
                observation_from_exception(
                    exc,
                    provider=self.name,
                    operation="places_discovery",
                    stage="provider",
                    safe_context={"input_shape": "place_search"},
                )
            )
            raise

    async def details(self, place: Place) -> Place:
        return place

    async def evidence(self, place: Place) -> list[ProviderEvidence]:
        observed_at = datetime.now(UTC)
        return [
            ProviderEvidence(
                source_type="discovery_provider",
                source_name=self.name,
                signal_type="EXISTENCE",
                value=True,
                normalized_value=float(place.metadata.get("existence_confidence", 0.5)),
                observed_at=observed_at,
                expires_at=evidence_expires_at(
                    self.name, "EXISTENCE", place.entity_type, observed_at
                ),
                reliability_weight=0.65,
            )
        ]

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    def _normalize(self, value, entity_type: str, position: int) -> Place | None:
        if not isinstance(value, dict):
            return None
        properties = value.get("properties") if isinstance(value.get("properties"), dict) else value
        provider_id = _text(
            properties.get("id")
            or properties.get("element_id")
            or properties.get("place_id")
            or value.get("id")
        )
        name_value = properties.get("name") or properties.get("display_name")
        if isinstance(name_value, dict):
            name_value = name_value.get("primary") or name_value.get("text")
        name = _text(name_value)
        if not provider_id or not name:
            return None
        geometry = value.get("geometry") if isinstance(value.get("geometry"), dict) else {}
        coordinates = geometry.get("coordinates")
        longitude = latitude = None
        if isinstance(coordinates, (list, tuple)) and len(coordinates) >= 2:
            longitude = _number(coordinates[0], -180, 180)
            latitude = _number(coordinates[1], -90, 90)
        if latitude is None:
            latitude = _number(properties.get("latitude"), -90, 90)
            longitude = _number(properties.get("longitude"), -180, 180)
        categories = _overture_categories(properties.get("categories"))
        existence = properties.get("confidence", properties.get("existence_confidence", 0.5))
        existence_confidence = _bounded_number(existence, 0, 1, 0.5)
        return Place(
            id=f"{self.name}:{provider_id}",
            entity_type=entity_type,
            provider=self.name,
            provider_id=provider_id,
            name=name,
            address=_text(properties.get("address") or properties.get("formatted_address")),
            latitude=latitude,
            longitude=longitude,
            categories=categories,
            website=_text(properties.get("website")),
            phone=_text(properties.get("phone")),
            metadata={
                "retrieval_position": position,
                "existence_confidence": existence_confidence,
                "overture_confidence": existence_confidence,
                "operating_status": _text(properties.get("operating_status")) or "UNKNOWN",
                "evidence_source_count": 1,
                "evidence_expires_at": evidence_expires_at(
                    self.name, "EXISTENCE", entity_type, datetime.now(UTC)
                ).isoformat(),
            },
        )


class OvertureGooglePlaceProvider:
    """Discover broadly with Overture, then enrich only a bounded shortlist in Google."""

    name = "overture_google"

    def __init__(
        self,
        discovery: OverturePlaceProvider,
        enrichment: GooglePlacesProvider,
        *,
        shortlist_multiplier: int = 2,
    ) -> None:
        self.discovery = discovery
        self.enrichment = enrichment
        self.shortlist_multiplier = max(1, shortlist_multiplier)
        self.last_failure_observations: list[FailureObservation] = []

    async def search(self, request: RecommendationRequest, *, limit: int) -> list[Place]:
        self.last_failure_observations = []
        if request.sightseeing:
            places = await self.enrichment.search(request, limit=limit)
            self.last_search_provider_calls = self.enrichment.last_search_provider_calls
            self.last_search_provider_failures = self.enrichment.last_search_provider_failures
            self.last_failure_observations = list(
                getattr(self.enrichment, "last_failure_observations", ())
            )
            return places
        discovered = await self.discovery.search(request, limit=min(100, max(limit * 5, 20)))
        self.last_failure_observations = list(
            getattr(self.discovery, "last_failure_observations", ())
        )
        shortlist = [
            place
            for place in discovered
            if float(place.metadata.get("existence_confidence", 0)) >= 0.5
        ][
            : min(
                max(limit * self.shortlist_multiplier, limit),
                max(0, request.provider_call_budget - 1),
            )
        ]
        enriched: list[Place] = []
        self.last_search_provider_calls = 1
        for place in shortlist:
            self.last_search_provider_calls += 1
            try:
                google = await self.enrichment.enrich(place)
            except (httpx.HTTPError, ValueError) as exc:
                self.last_failure_observations.extend(
                    getattr(self.enrichment, "last_failure_observations", ())
                )
                if not getattr(self.enrichment, "last_failure_observations", None):
                    self.last_failure_observations.append(
                        observation_from_exception(
                            exc,
                            provider=self.enrichment.name,
                            operation="places_enrichment",
                            stage="provider",
                            safe_context={"input_shape": "place_enrichment"},
                        )
                    )
                continue
            if google.provider != self.enrichment.name or not google.provider_id:
                continue
            enriched.append(
                place.model_copy(
                    update={
                        "address": google.address or place.address,
                        "latitude": google.latitude or place.latitude,
                        "longitude": google.longitude or place.longitude,
                        "categories": google.categories or place.categories,
                        "price_level": google.price_level,
                        "rating": google.rating,
                        "review_count": google.review_count,
                        "website": google.website or place.website,
                        "metadata": {
                            **place.metadata,
                            **google.metadata,
                            "discovery_provider": self.discovery.name,
                            "google_place_id": google.provider_id,
                            "evidence_source_count": 2,
                        },
                    }
                )
            )
        # Keep un-enriched discovery rows only as evidence-bound candidates; the
        # PROVEN_ONLY gate will reject them rather than letting them pad results.
        return [*enriched, *[place for place in shortlist if place not in enriched]]

    async def details(self, place: Place) -> Place:
        return await self.enrichment.details(place)

    async def evidence(self, place: Place) -> Sequence[ProviderEvidence]:
        discovery = await self.discovery.evidence(place)
        enriched = await self.enrichment.evidence(place)
        return [*discovery, *enriched]

    async def aclose(self) -> None:
        await self.discovery.aclose()
        await self.enrichment.aclose()


class GooglePlacesProvider:
    """Minimal Places API (New) adapter returning normalized place facts."""

    name = "google_places"
    field_mask = ",".join(
        (
            "places.id",
            "places.displayName",
            "places.formattedAddress",
            "places.location",
            "places.primaryType",
            "places.primaryTypeDisplayName",
            "places.types",
            "places.rating",
            "places.userRatingCount",
            "places.businessStatus",
            "places.googleMapsUri",
        )
    )

    def __init__(
        self,
        api_key: str,
        *,
        client: httpx.AsyncClient | None = None,
        base_url: str = "https://places.googleapis.com/v1",
    ) -> None:
        if not api_key.strip():
            raise ValueError("Google Places API key is required")
        self._api_key = api_key
        self._base_url = base_url.rstrip("/")
        self._client = client or httpx.AsyncClient(timeout=15)
        self._owns_client = client is None
        self.last_search_provider_calls = 0
        self.last_search_provider_failures = 0
        self.last_failure_observations: list[FailureObservation] = []

    def _record_failure(self, observation: FailureObservation) -> None:
        if not any(
            item.fingerprint == observation.fingerprint and item.code == observation.code
            for item in self.last_failure_observations
        ):
            self.last_failure_observations.append(observation)

    async def search(self, request: RecommendationRequest, *, limit: int) -> list[Place]:
        self.last_search_provider_failures = 0
        self.last_failure_observations = []
        try:
            if request.sightseeing is not None:
                return await self._sightseeing_search(request)
            query = _provider_query(request)
            if request.context.destination and request.provider_call_budget < 2:
                raise ValueError("Destination-scoped search needs a budget of at least two calls")
            bounds = (
                await self._destination_bounds(request.context.destination)
                if request.context.destination
                else None
            )
            places = await self._search_values(
                query,
                limit=limit,
                bounds=bounds,
                price=request.entity_type == "restaurant"
                or request.constraints.price_max is not None,
                dietary="vegetarian" in request.constraints.dietary_required,
                opening_hours=request.constraints.open_at is not None,
            )
            self.last_search_provider_calls = 2 if bounds else 1
            entity_type = "restaurant" if request.entity_type == "restaurant" else "activity"
            return [
                place
                for place in (
                    self._normalize(item, entity_type, index)
                    for index, item in enumerate(places, 1)
                )
                if place is not None
                and (not bounds or inside_bounds(place.latitude, place.longitude, bounds))
            ]
        except Exception as exc:
            self._record_failure(
                observation_from_exception(
                    exc,
                    provider=self.name,
                    operation="places_search",
                    stage="provider",
                    safe_context={
                        "input_shape": (
                            "sightseeing_request"
                            if request.sightseeing is not None
                            else "place_search"
                        )
                    },
                )
            )
            raise

    async def _sightseeing_search(self, request):
        destination = request.context.destination
        if not destination:
            raise ValueError("A destination is required to plan sightseeing")
        self.last_search_provider_failures = 0
        legs = list(request.sightseeing.destination_legs)
        if len(legs) > 1:
            return await self._multi_destination_sightseeing_search(request, legs)
        destination_query = destination_name(destination)
        bounds = await self._destination_bounds(destination)
        themes_by_interest = {
            "culture": (
                "landmarks and monuments",
                "museums and cultural attractions",
                "historic architecture",
                "art galleries and cultural districts",
            ),
            "food": (
                "food markets and culinary neighborhoods",
                "local markets and food halls",
                "street food districts",
                "historic shopping streets and cafe neighborhoods",
            ),
            "outdoors": (
                "parks and gardens",
                "scenic viewpoints",
                "waterfront walks",
                "botanical gardens and nature trails",
            ),
        }
        # Keep the same four-theme budget; interleave interests before searching deeper.
        themes = [
            (interest, themes_by_interest[interest][index])
            for index in range(4)
            for interest in request.sightseeing.interests
        ][:4]
        lanes = [("famous", "famous must-see"), ("local", "less-known local")]
        if request.sightseeing.famous_share == 0:
            lanes = lanes[1:]
        elif request.sightseeing.famous_share == 1:
            lanes = lanes[:1]
        activity_style = (
            request.sightseeing.plan_description
            if request.sightseeing.plan_description != "surprise me"
            else ""
        )
        dining_style = " ".join(
            part
            for part in (
                activity_style,
                "prefer local cuisine" if request.sightseeing.local_cuisine == "local" else "",
                "open to any good cuisine" if request.sightseeing.local_cuisine == "open" else "",
                (
                    "only fully vegetarian or vegan restaurants"
                    if request.sightseeing.vegetarian_scope == "strict"
                    else "restaurants with good vegetarian options"
                    if request.sightseeing.vegetarian_scope == "options"
                    else ""
                ),
            )
            if part
        )
        places, failures = [], 0
        # Interleave lanes so a smaller budget still searches both styles.
        searches = [
            ("famous", "must_see", f"{name} in {destination_query}")
            for name in request.sightseeing.must_see
        ]
        day_trip_bounds = (
            expanded_bounds(bounds)
            if request.sightseeing.day_trip_preference == "include_day_trips"
            else None
        )
        if day_trip_bounds:
            searches.append(
                (
                    "local",
                    "day_trip",
                    f"nearby day trips from {destination_query}: castles, historic towns, gardens, "
                    "and cultural sites within about two hours",
                )
            )
        if request.sightseeing.include_meals:
            meal_words = " and ".join(request.sightseeing.meal_slots) or "lunch and dinner"
            searches += [
                (
                    "local",
                    "dining",
                    " ".join(
                        part
                        for part in (
                            request.sightseeing.food_preferences,
                            dining_style,
                            theme,
                            "in",
                            destination_query,
                        )
                        if part
                    ),
                )
                for theme in (f"restaurants for {meal_words}", f"cafes for {meal_words}")
            ]
        if request.sightseeing.shopping_interests:
            searches.append(
                (
                    "local",
                    "shopping",
                    f"{request.sightseeing.shopping_interests} shopping in {destination_query}",
                )
            )
        searches += [
            (lane, interest, f"{prefix} {theme} in {destination_query}")
            for interest, theme in themes
            for lane, prefix in lanes
        ]
        if activity_style:
            searches = [
                (
                    lane,
                    interest,
                    query
                    if interest in {"dining", "must_see"}
                    else query.replace(
                        f" in {destination_query}", f" {activity_style} in {destination_query}"
                    ),
                )
                for lane, interest, query in searches
            ]
        searches = searches[: max(0, request.provider_call_budget - 1)]
        from .intent import parse_recommendation_query

        _, food_constraints = parse_recommendation_query(
            request.sightseeing.food_preferences or "food"
        )

        async def search(interest, query):
            try:
                return await self._search_values(
                    query,
                    limit=20,
                    opening_hours=True,
                    bounds=day_trip_bounds if interest == "day_trip" else bounds,
                    price=interest == "dining",
                    dietary=interest == "dining"
                    and "vegetarian" in food_constraints.dietary_required,
                )
            except (httpx.HTTPError, ValueError) as exc:
                self._record_failure(
                    observation_from_exception(
                        exc,
                        provider=self.name,
                        operation="places_search_text",
                        stage="provider",
                        safe_context={"input_shape": "sightseeing_query"},
                    )
                )
                return None

        completed = []
        for offset in range(0, len(searches), 2):
            batch = searches[offset : offset + 2]
            batches = await asyncio.gather(
                *(search(interest, query) for _, interest, query in batch)
            )
            completed.extend(batch)
            for (lane, interest, _), values in zip(batch, batches, strict=True):
                if values is None:
                    failures += 1
                    continue
                for value in values:
                    place = self._normalize(
                        value, "restaurant" if interest == "dining" else "activity", len(places) + 1
                    )
                    search_bounds = day_trip_bounds if interest == "day_trip" else bounds
                    if not place or (interest == "day_trip" and place.entity_type == "restaurant"):
                        continue
                    if not inside_bounds(place.latitude, place.longitude, search_bounds):
                        continue
                    is_day_trip = interest == "day_trip" and not inside_bounds(
                        place.latitude, place.longitude, bounds
                    )
                    if interest == "day_trip" and not is_day_trip:
                        continue
                    if place:
                        place.metadata["destination_scope"] = {
                            "name": destination,
                            "bounds": bounds,
                        }
                        place.metadata["discovery_lane"] = lane
                        place.metadata["search_interest"] = interest
                        place.metadata["day_trip"] = is_day_trip
                        places.append(place)
            # Use the same eligibility and duplicate checks as final ranking before stopping.
            if self._enough_candidates(places, request, completed):
                break
        self.last_search_provider_calls = 1 + len(completed)
        self.last_search_provider_failures = failures
        if not places and failures:
            raise FailureAttributionError(
                "Sightseeing searches failed",
                self.last_failure_observations[0]
                if self.last_failure_observations
                else observation_from_exception(
                    ValueError("Sightseeing searches failed"),
                    provider=self.name,
                    operation="places_search",
                    stage="provider",
                ),
            )
        return list({place.id: place for place in places}.values())[:200]

    async def _multi_destination_sightseeing_search(self, request, legs):
        """Retrieve each ordered leg separately so city evidence never crosses a boundary."""

        minimum_budget = len(legs) * 2
        if request.provider_call_budget < minimum_budget:
            raise ValueError(f"A combined itinerary needs at least {minimum_budget} provider calls")
        places = []
        failures = 0
        remaining_budget = request.provider_call_budget
        for index, leg in enumerate(legs):
            legs_left = len(legs) - index
            leg_budget = max(2, remaining_budget // legs_left)
            leg_preferences = request.sightseeing.model_copy(update={"destination_legs": []})
            leg_request = request.model_copy(
                update={
                    "context": request.context.model_copy(update={"destination": leg}),
                    "sightseeing": leg_preferences,
                    "provider_call_budget": leg_budget,
                }
            )
            try:
                found = await self._sightseeing_search(leg_request)
            except ValueError as exc:
                observation = getattr(exc, "observation", None)
                if not isinstance(observation, FailureObservation):
                    observation = observation_from_exception(
                        exc,
                        provider=self.name,
                        operation="destination_bounds",
                        stage="provider",
                        safe_context={"input_shape": "destination_text"},
                    )
                self._record_failure(observation)
                failures += max(1, self.last_search_provider_failures)
                remaining_budget -= leg_budget
                continue
            failures += self.last_search_provider_failures
            remaining_budget -= min(leg_budget, self.last_search_provider_calls)
            for place in found[: max(1, 200 // len(legs))]:
                place.metadata.update(
                    {
                        "destination_leg": leg,
                        "destination_leg_index": index,
                    }
                )
                places.append(place)
        self.last_search_provider_calls = request.provider_call_budget - max(remaining_budget, 0)
        self.last_search_provider_failures = failures
        if not places and failures:
            raise FailureAttributionError(
                "Combined sightseeing searches failed",
                self.last_failure_observations[0]
                if self.last_failure_observations
                else observation_from_exception(
                    ValueError("Combined sightseeing searches failed"),
                    provider=self.name,
                    operation="places_search",
                    stage="provider",
                ),
            )
        return list(
            {(place.metadata.get("destination_leg"), place.id): place for place in places}.values()
        )[:200]

    def _enough_candidates(self, places, request, completed):
        from .config import default_pack_loader
        from .engine import default_engine

        preferences = request.sightseeing
        if sum(interest == "must_see" for _, interest, _ in completed) < len(preferences.must_see):
            return False
        searched_interests = {interest for _, interest, _ in completed}
        if not set(preferences.interests).issubset(searched_interests):
            return False
        if preferences.day_trip_preference == "include_day_trips" and not any(
            place.metadata.get("day_trip") is True for place in places
        ):
            return False
        # ponytail: day-fit checks stay in the planner; move them here if early stops cause gaps.
        unique = list({place.id: place for place in places}.values())[:200]
        result = default_engine().rank(
            request,
            [
                RecommendationCandidate(place=place, retrieval_position=i)
                for i, place in enumerate(unique, 1)
            ],
            default_pack_loader().load(request.pack_id or "general"),
        )
        eligible = [item.place for item in result.candidate_evaluations if item.passed_filters]
        activities = [place for place in eligible if place.entity_type != "restaurant"]
        # request.limit already includes spare alternatives for scheduling and substitutions.
        meal_target = (
            (
                request.planning_days * len(preferences.meal_slots) + 1
                if request.planning_days is not None
                else max(1, request.limit // (preferences.stops_per_day + 1) // 2 + 1)
            )
            if preferences.include_meals
            else 0
        )
        activity_target = request.limit - meal_target
        famous_target = round(activity_target * preferences.famous_share)
        counts = {
            lane: sum(place.metadata.get("discovery_lane") == lane for place in activities)
            for lane in ("famous", "local")
        }
        return (
            counts["famous"] >= famous_target
            and counts["local"] >= activity_target - famous_target
            and len(eligible) - len(activities) >= meal_target
        )

    async def enrich(self, place: Place) -> Place:
        query = " ".join(part for part in (place.name, place.address) if part)
        values = await self._search_values(query, limit=3, price=place.entity_type == "restaurant")
        entity_type = "restaurant" if place.entity_type == "restaurant" else "activity"
        normalized = [
            item
            for item in (
                self._normalize(value, entity_type, index) for index, value in enumerate(values, 1)
            )
            if item is not None
        ]
        return normalized[0] if normalized else place

    async def _destination_bounds(self, destination):
        destination = destination_name(destination)
        values = await self._search_values(destination, limit=3, locality=True)
        for value in values:
            name = normalized((value.get("displayName") or {}).get("text", ""))
            address = normalized(value.get("formattedAddress") or "")
            wanted = normalized(destination)
            if (
                name
                and (wanted == name or wanted.startswith(name + " "))
                and set(wanted.split()).issubset(set((name + " " + address).split()))
                and "locality" in (value.get("types") or [])
            ):
                bounds = value.get("viewport")
                location = value.get("location") or {}
                if inside_bounds(location.get("latitude"), location.get("longitude"), bounds):
                    return bounds
        input_shape = (
            "airport_code" if re.fullmatch(r"[A-Z]{3}", destination.strip()) else "destination_text"
        )
        raise FailureAttributionError(
            "Could not verify the destination boundary. Please specify city and country.",
            destination_observation(input_shape=input_shape),
        )

    async def _search_values(
        self,
        query: str,
        *,
        limit: int,
        opening_hours: bool = False,
        bounds=None,
        locality=False,
        price=False,
        dietary=False,
    ) -> list[dict]:
        self.last_search_provider_calls = 1
        fields = (
            "places.displayName,places.formattedAddress,places.location,places.types,places.viewport"
            if locality
            else self.field_mask
            + (",places.regularOpeningHours" if opening_hours else "")
            + (",places.priceLevel" if price else "")
            + (",places.servesVegetarianFood" if dietary else "")
        )
        response = await self._client.post(
            f"{self._base_url}/places:searchText",
            headers={"X-Goog-Api-Key": self._api_key, "X-Goog-FieldMask": fields},
            json={
                "textQuery": query,
                "pageSize": min(max(limit, 1), 20),
                "languageCode": "en",
                **({"locationRestriction": {"rectangle": bounds}} if bounds else {}),
            },
        )
        response.raise_for_status()
        payload = response.json()
        places = payload.get("places") if isinstance(payload, dict) else None
        if not isinstance(places, list):
            raise ValueError("Google Places response did not include places")
        return places

    async def details(self, place: Place) -> Place:
        return place

    async def evidence(self, place: Place) -> list[ProviderEvidence]:
        """Expose short-lived derived evidence without retaining raw provider payloads."""

        observed_at = datetime.now(UTC)
        evidence = [
            ProviderEvidence(
                source_type="place_provider",
                source_name=self.name,
                signal_type="EXISTENCE",
                value=True,
                normalized_value=float(place.metadata.get("existence_confidence", 0.95)),
                observed_at=observed_at,
                expires_at=evidence_expires_at(
                    self.name, "EXISTENCE", place.entity_type, observed_at
                ),
                reliability_weight=0.8,
            )
        ]
        if place.rating is not None:
            evidence.append(
                ProviderEvidence(
                    source_type="place_provider",
                    source_name=self.name,
                    signal_type="RATING",
                    value=place.rating,
                    normalized_value=place.rating / 5,
                    observed_at=observed_at,
                    expires_at=evidence_expires_at(
                        self.name, "RATING", place.entity_type, observed_at
                    ),
                    reliability_weight=0.8,
                    metadata={"review_count": place.review_count},
                )
            )
        status = place.metadata.get("business_status")
        if status:
            evidence.append(
                ProviderEvidence(
                    source_type="place_provider",
                    source_name=self.name,
                    signal_type="OPERATING_STATUS",
                    value=status,
                    normalized_value=1.0 if status == "OPERATIONAL" else 0.0,
                    observed_at=observed_at,
                    expires_at=evidence_expires_at(
                        self.name, "OPERATING_STATUS", place.entity_type, observed_at
                    ),
                    reliability_weight=0.9,
                )
            )
        return evidence

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    def _normalize(self, value, entity_type: str, position: int) -> Place | None:
        if not isinstance(value, dict) or not isinstance(value.get("id"), str):
            return None
        display_name = value.get("displayName")
        name = display_name.get("text") if isinstance(display_name, dict) else None
        if not isinstance(name, str) or not name.strip():
            return None
        location = value.get("location") if isinstance(value.get("location"), dict) else {}
        types = _texts(value.get("types"))
        primary_type = _text(value.get("primaryType"))
        categories = [primary_type, *types] if primary_type else types
        is_dining = bool(
            set(categories) & {"restaurant", "cafe", "bakery", "meal_takeaway", "food_court"}
        )
        if entity_type == "restaurant" and not is_dining:
            return None
        if is_dining:
            entity_type = "restaurant"
        summary = value.get("editorialSummary")
        type_label = value.get("primaryTypeDisplayName")
        return Place(
            id=f"{self.name}:{value['id']}",
            entity_type=entity_type,
            provider=self.name,
            provider_id=value["id"],
            name=name.strip(),
            address=_text(value.get("formattedAddress")),
            latitude=_number(location.get("latitude"), -90, 90),
            longitude=_number(location.get("longitude"), -180, 180),
            categories=list(dict.fromkeys(categories)),
            description=(_text(summary.get("text")) if isinstance(summary, dict) else None)
            or (_text(type_label.get("text")) if isinstance(type_label, dict) else None)
            or (primary_type or "Place to visit").replace("_", " "),
            dietary_features=(["vegetarian"] if value.get("servesVegetarianFood") is True else [])
            + [
                diet.replace("_", "-")
                for diet in ("vegan", "vegetarian", "halal", "gluten_free")
                if diet + "_restaurant" in types
            ],
            price_level=_google_price_level(value.get("priceLevel")),
            rating=_number(value.get("rating"), 0, 5),
            review_count=_integer(value.get("userRatingCount"), 0, None),
            website=_text(value.get("googleMapsUri")),
            metadata={
                "retrieval_position": position,
                "google_types": types,
                "strict_vegetarian": any(
                    value in {"vegetarian_restaurant", "vegan_restaurant"} for value in types
                ),
                "regular_opening_hours": value.get("regularOpeningHours"),
                "business_status": _text(value.get("businessStatus")),
                "existence_confidence": 0.95,
                "evidence_source_count": 1,
                "evidence_expires_at": evidence_expires_at(
                    self.name, "EXISTENCE", entity_type, datetime.now(UTC)
                ).isoformat(),
            },
        )


def _route_location(value: str) -> dict[str, object]:
    """Use a coordinate location when the planner supplies ``lat,lon``."""

    parts = value.split(",", 1)
    if len(parts) == 2:
        try:
            latitude, longitude = (float(part.strip()) for part in parts)
        except ValueError:
            pass
        else:
            if -90 <= latitude <= 90 and -180 <= longitude <= 180:
                return {"location": {"latLng": {"latitude": latitude, "longitude": longitude}}}
    return {"address": value}


class GoogleRoutesProvider:
    """Bounded Google Routes adapter for actual detour estimates."""

    name = "google_routes"
    verified = True
    field_mask = "routes.duration,routes.distanceMeters"

    def __init__(
        self,
        api_key: str,
        *,
        client: httpx.AsyncClient | None = None,
        base_url: str = "https://routes.googleapis.com",
    ) -> None:
        if not api_key.strip():
            raise ValueError("Google Routes API key is required")
        self._api_key = api_key
        self._base_url = base_url.rstrip("/")
        self._client = client or httpx.AsyncClient(timeout=15)
        self._owns_client = client is None
        self.last_failure_observations: list[FailureObservation] = []

    def _record_failure(self, observation: FailureObservation) -> None:
        if not any(
            item.fingerprint == observation.fingerprint for item in self.last_failure_observations
        ):
            self.last_failure_observations.append(observation)

    async def route(self, origin: str, destination: str, *, travel_mode: str) -> RouteEstimate:
        try:
            mode = {
                "walking": "WALK",
                "driving": "DRIVE",
                "bicycling": "BICYCLE",
                "transit": "TRANSIT",
            }.get(travel_mode.casefold(), "WALK")
            payload = {
                "origin": _route_location(origin),
                "destination": _route_location(destination),
                "travelMode": mode,
            }
            if mode == "DRIVE":
                payload["routingPreference"] = "TRAFFIC_AWARE"
            response = await self._client.post(
                f"{self._base_url}/directions/v2:computeRoutes",
                headers={
                    "X-Goog-Api-Key": self._api_key,
                    "X-Goog-FieldMask": self.field_mask,
                },
                json=payload,
            )
            response.raise_for_status()
            payload = response.json()
            routes = payload.get("routes") if isinstance(payload, dict) else None
            route = routes[0] if isinstance(routes, list) and routes else None
            if not isinstance(route, dict):
                raise ValueError("Google Routes response did not include a route")
            duration = _duration_seconds(route.get("duration"))
            distance = route.get("distanceMeters")
            if duration is None or not isinstance(distance, (int, float)):
                raise ValueError("Google Routes response omitted duration or distance")
            return RouteEstimate(
                origin=origin,
                destination=destination,
                travel_mode=travel_mode,
                duration_minutes=duration / 60,
                distance_km=float(distance) / 1000,
                source=self.name,
                verified=self.verified,
            )
        except Exception as exc:
            self._record_failure(
                observation_from_exception(
                    exc,
                    provider=self.name,
                    operation="route",
                    stage="routing",
                    safe_context={"route_kind": "point_to_point"},
                )
            )
            raise

    async def route_via(
        self,
        origin: str,
        place: Place,
        destination: str,
        *,
        travel_mode: str,
    ) -> PlaceRouteEstimate:
        place_location = place.address or place.name
        first = await self.route(origin, place_location, travel_mode=travel_mode)
        second = await self.route(place_location, destination, travel_mode=travel_mode)
        return PlaceRouteEstimate(
            place_id=place.id,
            with_place_minutes=first.duration_minutes + second.duration_minutes,
            detour_distance_km=first.distance_km + second.distance_km,
            source=self.name,
            verified=self.verified and first.verified and second.verified,
        )

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()


class CachedPlaceProvider:
    """Bounded per-process cache for normalized provider results."""

    name = "cached"

    def __init__(
        self,
        provider: PlaceProvider,
        *,
        ttl_seconds: float = 300,
        max_entries: int = 256,
        clock=monotonic,
    ) -> None:
        if ttl_seconds < 0:
            raise ValueError("place cache TTL must be non-negative")
        if max_entries < 1:
            raise ValueError("place cache max_entries must be positive")
        self.provider = provider
        self.ttl_seconds = ttl_seconds
        self.max_entries = max_entries
        self._clock = clock
        self._search_cache: dict[str, tuple[float, tuple[Place, ...]]] = {}
        self._details_cache: dict[str, tuple[float, Place]] = {}
        self.last_search_cache_hit = False
        self.last_search_provider_calls = 0
        self.last_search_provider_failures = 0
        self.last_failure_observations: list[FailureObservation] = []

    async def search(self, request: RecommendationRequest, *, limit: int) -> list[Place]:
        key = _request_cache_key(request, limit)
        now = self._clock()
        cached = self._search_cache.get(key)
        if cached is not None and cached[0] > now:
            self.last_search_cache_hit = True
            self.last_search_provider_calls = 0
            self.last_search_provider_failures = 0
            self.last_failure_observations = []
            return list(cached[1])
        self.last_search_cache_hit = False
        try:
            places = tuple(await self.provider.search(request, limit=limit))
        except Exception:
            self.last_failure_observations = list(
                getattr(self.provider, "last_failure_observations", ())
            )
            raise
        self.last_search_provider_calls = int(
            getattr(self.provider, "last_search_provider_calls", 1)
        )
        self.last_search_provider_failures = int(
            getattr(self.provider, "last_search_provider_failures", 0)
        )
        self.last_failure_observations = list(
            getattr(self.provider, "last_failure_observations", ())
        )
        if not self.last_search_provider_failures:
            self._put(self._search_cache, key, places, now)
        return list(places)

    async def details(self, place: Place) -> Place:
        key = f"{place.provider}:{place.provider_id or place.id}"
        now = self._clock()
        cached = self._details_cache.get(key)
        if cached is not None and cached[0] > now:
            return cached[1]
        detailed = await self.provider.details(place)
        self._put(self._details_cache, key, detailed, now)
        return detailed

    async def evidence(self, place: Place) -> Sequence[ProviderEvidence]:
        evidence = getattr(self.provider, "evidence", None)
        if evidence is None:
            return ()
        return await evidence(place)

    async def aclose(self) -> None:
        close = getattr(self.provider, "aclose", None)
        if close is not None:
            result = close()
            if hasattr(result, "__await__"):
                await result

    def clear(self) -> None:
        self._search_cache.clear()
        self._details_cache.clear()

    def _put(self, cache, key, value, now: float) -> None:
        cache[key] = (now + self.ttl_seconds, value)
        expired = [item for item, (expires_at, _) in cache.items() if expires_at <= now]
        for item in expired:
            cache.pop(item, None)
        while len(cache) > self.max_entries:
            oldest = min(cache, key=lambda item: cache[item][0])
            cache.pop(oldest, None)


def _request_cache_key(request: RecommendationRequest, limit: int) -> str:
    context = request.context.model_dump(mode="json")
    context.pop("trip_id", None)
    context.pop("execution", None)
    context.pop("replan", None)
    payload = {
        "entity_type": request.entity_type,
        "query": request.query,
        "mode": request.mode.value,
        "intent": request.intent.model_dump(mode="json") if request.intent else None,
        "constraints": request.constraints.model_dump(mode="json"),
        "context": context,
        "limit": limit,
        "requested_count": request.limit,
        "planning_days": request.planning_days,
        "policy": request.policy,
        "pack_id": request.pack_id,
        "pack_version": request.pack_version,
        "provider_call_budget": request.provider_call_budget,
        "sightseeing": request.sightseeing.model_dump() if request.sightseeing else None,
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()


def _provider_query(request: RecommendationRequest) -> str:
    query = request.query
    if request.entity_type in {"activity", "any"} and is_broad_sightseeing_request(query):
        query = "top famous must-see landmarks and cultural attractions"
    context = request.context
    destination = destination_name(context.destination)
    if (
        context.location_intent
        in {
            LocationIntent.ALONG_ROUTE,
            LocationIntent.BETWEEN_STOPS,
            LocationIntent.WITHIN_ITINERARY_GAP,
        }
        and context.route_origin
        and context.route_destination
    ):
        return f"{query} along the route from {context.route_origin} to {context.route_destination}"
    nearby = {
        LocationIntent.NEAR_CURRENT_LOCATION: context.current_location,
        LocationIntent.NEAR_NEXT_ITINERARY_STOP: context.next_commitment_location,
        LocationIntent.NEAR_HOTEL: context.hotel_location,
        LocationIntent.NEAR_DESTINATION: destination,
    }.get(context.location_intent)
    if nearby:
        return f"{query} near {nearby}"
    if destination:
        return f"{query} in {destination}"
    return query


def _text(value) -> str | None:
    return value.strip() if isinstance(value, str) and value.strip() else None


def _texts(value) -> list[str]:
    return (
        [item.strip() for item in value if isinstance(item, str) and item.strip()]
        if isinstance(value, (list, tuple, set))
        else []
    )


def _number(value, minimum: float, maximum: float) -> float | None:
    if (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and minimum <= value <= maximum
    ):
        return float(value)
    return None


def _integer(value, minimum: int, maximum: int | None) -> int | None:
    if (
        isinstance(value, int)
        and not isinstance(value, bool)
        and value >= minimum
        and (maximum is None or value <= maximum)
    ):
        return value
    return None


def _google_price_level(value) -> int | None:
    return {
        "PRICE_LEVEL_FREE": 1,
        "PRICE_LEVEL_INEXPENSIVE": 1,
        "PRICE_LEVEL_MODERATE": 2,
        "PRICE_LEVEL_EXPENSIVE": 3,
        "PRICE_LEVEL_VERY_EXPENSIVE": 4,
    }.get(value)


def _bounded_number(value, minimum: float, maximum: float, fallback: float) -> float:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return max(minimum, min(maximum, float(value)))
    return fallback


def _overture_categories(value) -> list[str]:
    if isinstance(value, dict):
        values = [value.get("primary"), *(value.get("alternate") or [])]
    else:
        values = value if isinstance(value, (list, tuple, set)) else []
    return [item.strip() for item in values if isinstance(item, str) and item.strip()][:30]


def _duration_seconds(value) -> float | None:
    if not isinstance(value, str):
        return None
    match = re.fullmatch(r"(\d+(?:\.\d+)?)s", value)
    return float(match.group(1)) if match else None


class StaticPlaceProvider:
    """Small deterministic provider for evals and local development."""

    name = "static"

    def __init__(self, places: Sequence[Place]) -> None:
        self.places = tuple(places)

    async def search(self, request: RecommendationRequest, *, limit: int) -> list[Place]:
        return list(self.places[:limit])

    async def details(self, place: Place) -> Place:
        return place
