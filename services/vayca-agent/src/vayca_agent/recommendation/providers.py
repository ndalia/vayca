"""Provider-neutral place retrieval adapters."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Sequence
from time import monotonic
from typing import Protocol

import httpx

from vayca_agent.domain.providers import SearchResult
from vayca_agent.providers.base import SearchProvider

from .models import Place, RecommendationRequest


class PlaceProvider(Protocol):
    """The engine only depends on normalized place data, never a provider SDK."""

    name: str

    async def search(self, request: RecommendationRequest, *, limit: int) -> Sequence[Place]:
        """Return normalized candidates; provider facts remain in place metadata."""

    async def details(self, place: Place) -> Place:
        """Refresh one normalized candidate when a provider supports details."""


class SearchProviderPlaceAdapter:
    """Adapt VAYCA's existing bounded SearchProvider to the place seam."""

    name = "search"

    def __init__(self, provider: SearchProvider) -> None:
        self.provider = provider

    async def search(self, request: RecommendationRequest, *, limit: int) -> list[Place]:
        query = request.query
        if request.context.destination:
            query = f"{query} in {request.context.destination}"
        results = await self.provider.search(query, limit=limit)
        return [
            self._place(result, request.entity_type, index)
            for index, result in enumerate(results, 1)
        ]

    async def details(self, place: Place) -> Place:
        return place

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
        query = request.query
        if request.context.destination:
            query = f"{query} in {request.context.destination}"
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
            metadata={"retrieval_position": position, "google_types": types},
        )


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


class StaticPlaceProvider:
    """Small deterministic provider for evals and local development."""

    name = "static"

    def __init__(self, places: Sequence[Place]) -> None:
        self.places = tuple(places)

    async def search(self, request: RecommendationRequest, *, limit: int) -> list[Place]:
        return list(self.places[:limit])

    async def details(self, place: Place) -> Place:
        return place
