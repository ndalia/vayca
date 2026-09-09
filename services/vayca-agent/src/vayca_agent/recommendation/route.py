"""Provider-neutral route and itinerary context contracts."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Protocol

from pydantic import Field

from vayca_agent.domain.base import DomainModel
from vayca_agent.domain.providers import RouteEstimate as ProviderRouteEstimate

from .models import DetourPreference, Place, RecommendationRequest


class RouteEstimate(DomainModel):
    origin: str
    destination: str
    travel_mode: str = "walking"
    duration_minutes: float = Field(ge=0)
    distance_km: float = Field(ge=0)
    geometry: list[tuple[float, float]] = Field(default_factory=list, max_length=5_000)


class PlaceRouteEstimate(DomainModel):
    place_id: str
    baseline_minutes: float | None = Field(default=None, ge=0)
    with_place_minutes: float | None = Field(default=None, ge=0)
    detour_minutes: float | None = Field(default=None, ge=0)
    detour_distance_km: float | None = Field(default=None, ge=0)
    route_fit_score: float = Field(default=0.5, ge=0, le=1)


class RoutingProvider(Protocol):
    name: str

    async def route(self, origin: str, destination: str, *, travel_mode: str) -> RouteEstimate:
        """Return a route estimate from a live or cached routing service."""

    async def route_via(
        self,
        origin: str,
        place: Place,
        destination: str,
        *,
        travel_mode: str,
    ) -> PlaceRouteEstimate:
        """Return actual incremental cost for visiting a place on a journey."""


class MapsRoutingAdapter:
    """Adapt VAYCA's existing MapsProvider to route-aware recommendations."""

    def __init__(self, provider) -> None:
        self.provider = provider
        self.name = getattr(provider, "name", "maps")

    async def route(self, origin: str, destination: str, *, travel_mode: str) -> RouteEstimate:
        del travel_mode
        route = await self.provider.route(origin, destination)
        return _normalize_route(route)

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


def _normalize_route(route: ProviderRouteEstimate) -> RouteEstimate:
    return RouteEstimate(
        origin=route.origin,
        destination=route.destination,
        duration_minutes=route.duration_minutes,
        distance_km=route.distance_km or 0,
    )


def route_fit_score(request: RecommendationRequest, place: Place) -> float:
    """Use provider-calculated detour metadata; never pretend straight-line distance is a route."""

    metadata = place.metadata
    explicit = metadata.get("route_fit_score")
    if isinstance(explicit, (int, float)):
        return max(0.0, min(1.0, float(explicit)))
    detour = metadata.get("detour_minutes")
    if not isinstance(detour, (int, float)):
        return 0.5
    tolerance = {
        DetourPreference.MINIMIZE_DETOURS: 5,
        DetourPreference.SMALL_DETOURS_OK: 15,
        DetourPreference.DESTINATION_WORTHY: 30,
        DetourPreference.UNKNOWN: 15,
    }[request.context.detour_preference]
    return max(0.0, min(1.0, 1 - float(detour) / tolerance))


def itinerary_fit_score(request: RecommendationRequest, place: Place) -> float:
    explicit = place.metadata.get("itinerary_fit_score")
    if isinstance(explicit, (int, float)):
        return max(0.0, min(1.0, float(explicit)))
    available = request.context.available_minutes
    duration = place.metadata.get("expected_duration_minutes")
    if isinstance(available, int) and isinstance(duration, (int, float)):
        return max(0.0, min(1.0, available / max(float(duration), 1)))
    return 0.5


def annotate_route_context(
    places: Sequence[Place], estimates: Sequence[PlaceRouteEstimate]
) -> list[Place]:
    """Attach only derived route facts to transient normalized places."""

    by_id = {item.place_id: item for item in estimates}
    return [
        place.model_copy(
            update={
                "metadata": {
                    **place.metadata,
                    **(
                        {
                            "detour_minutes": by_id[place.id].detour_minutes,
                            "detour_distance_km": by_id[place.id].detour_distance_km,
                            "route_fit_score": by_id[place.id].route_fit_score,
                        }
                        if place.id in by_id
                        else {}
                    ),
                }
            }
        )
        for place in places
    ]


__all__ = [
    "PlaceRouteEstimate",
    "RouteEstimate",
    "RoutingProvider",
    "MapsRoutingAdapter",
    "annotate_route_context",
    "itinerary_fit_score",
    "route_fit_score",
]
