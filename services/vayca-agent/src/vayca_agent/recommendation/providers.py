"""Provider-neutral place retrieval adapters."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Sequence
from time import monotonic
from typing import Protocol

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


class StaticPlaceProvider:
    """Small deterministic provider for evals and local development."""

    name = "static"

    def __init__(self, places: Sequence[Place]) -> None:
        self.places = tuple(places)

    async def search(self, request: RecommendationRequest, *, limit: int) -> list[Place]:
        return list(self.places[:limit])

    async def details(self, place: Place) -> Place:
        return place
