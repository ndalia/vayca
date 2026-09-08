"""Provider-neutral place retrieval adapters."""

from __future__ import annotations

from collections.abc import Sequence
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
            address=metadata.get("address"),
            latitude=metadata.get("latitude"),
            longitude=metadata.get("longitude"),
            categories=list(metadata.get("categories", [])),
            cuisines=list(metadata.get("cuisines", [])),
            price_level=metadata.get("price_level"),
            rating=metadata.get("rating"),
            review_count=metadata.get("review_count"),
            dietary_features=list(metadata.get("dietary_features", [])),
            website=result.url,
            description=result.snippet,
            metadata={"retrieval_position": position, **metadata},
        )


class StaticPlaceProvider:
    """Small deterministic provider for evals and local development."""

    name = "static"

    def __init__(self, places: Sequence[Place]) -> None:
        self.places = tuple(places)

    async def search(self, request: RecommendationRequest, *, limit: int) -> list[Place]:
        return list(self.places[:limit])

    async def details(self, place: Place) -> Place:
        return place
