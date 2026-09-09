"""Provider-neutral place retrieval adapters."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta
from time import monotonic
from typing import Protocol

import httpx

from vayca_agent.domain.providers import SearchResult
from vayca_agent.providers.base import SearchProvider

from .models import LocationIntent, Place, ProviderEvidence, RecommendationRequest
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
                signal_type="existence",
                value=True,
                normalized_value=float(place.metadata.get("existence_confidence", 0.95)),
                observed_at=observed_at,
                expires_at=observed_at + timedelta(hours=24),
                reliability_weight=0.8,
            )
        ]

    def _place(self, result: SearchResult, entity_type: str, position: int) -> Place:
        metadata = dict(result.metadata)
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
            "places.types",
            "places.rating",
            "places.userRatingCount",
            "places.priceLevel",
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

    async def search(self, request: RecommendationRequest, *, limit: int) -> list[Place]:
        query = _provider_query(request)
        response = await self._client.post(
            f"{self._base_url}/places:searchText",
            headers={
                "X-Goog-Api-Key": self._api_key,
                "X-Goog-FieldMask": self.field_mask,
            },
            json={"textQuery": query, "pageSize": min(max(limit, 1), 20)},
        )
        response.raise_for_status()
        payload = response.json()
        places = payload.get("places") if isinstance(payload, dict) else None
        if not isinstance(places, list):
            raise ValueError("Google Places response did not include places")
        entity_type = "restaurant" if request.entity_type == "restaurant" else "activity"
        return [
            place
            for place in (
                self._normalize(item, entity_type, index)
                for index, item in enumerate(places, 1)
            )
            if place is not None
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
                signal_type="existence",
                value=True,
                normalized_value=float(place.metadata.get("existence_confidence", 0.95)),
                observed_at=observed_at,
                expires_at=observed_at + timedelta(hours=24),
                reliability_weight=0.8,
            )
        ]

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
            price_level=_google_price_level(value.get("priceLevel")),
            rating=_number(value.get("rating"), 0, 5),
            review_count=_integer(value.get("userRatingCount"), 0, None),
            website=_text(value.get("googleMapsUri")),
            metadata={
                "retrieval_position": position,
                "google_types": types,
                "business_status": _text(value.get("businessStatus")),
                "existence_confidence": 0.95,
                "evidence_source_count": 1,
            },
        )


class GoogleRoutesProvider:
    """Bounded Google Routes adapter for actual detour estimates."""

    name = "google_routes"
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

    async def route(self, origin: str, destination: str, *, travel_mode: str) -> RouteEstimate:
        mode = {
            "walking": "WALK",
            "driving": "DRIVE",
            "bicycling": "BICYCLE",
            "transit": "TRANSIT",
        }.get(travel_mode.casefold(), "WALK")
        payload = {
            "origin": {"address": origin},
            "destination": {"address": destination},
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
        )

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

    async def search(self, request: RecommendationRequest, *, limit: int) -> list[Place]:
        key = _request_cache_key(request, limit)
        now = self._clock()
        cached = self._search_cache.get(key)
        if cached is not None and cached[0] > now:
            return list(cached[1])
        places = tuple(await self.provider.search(request, limit=limit))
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
    payload = {
        "entity_type": request.entity_type,
        "query": request.query,
        "intent": request.intent.model_dump(mode="json") if request.intent else None,
        "constraints": request.constraints.model_dump(mode="json"),
        "context": context,
        "limit": limit,
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()


def _provider_query(request: RecommendationRequest) -> str:
    query = request.query
    context = request.context
    if (
        context.location_intent in {
            LocationIntent.ALONG_ROUTE,
            LocationIntent.BETWEEN_STOPS,
            LocationIntent.WITHIN_ITINERARY_GAP,
        }
        and context.route_origin
        and context.route_destination
    ):
        return f"{query} along the route from {context.route_origin} to {context.route_destination}"
    if context.destination:
        return f"{query} in {context.destination}"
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
