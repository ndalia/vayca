"""Local canonical travel operations; optional MCP transport over existing provider DTOs."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import date
from typing import Annotated, TypeVar
from uuid import UUID

from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations
from pydantic import AwareDatetime, Field, validate_call

from vayca_agent.domain.providers import FlightObservation, WeatherForecast
from vayca_agent.places.constraints import OpeningHours, normalize_hours
from vayca_agent.providers.base import FlightProvider, WeatherProvider
from vayca_agent.recommendation.models import Place, RecommendationRequest
from vayca_agent.recommendation.providers import PlaceProvider
from vayca_agent.recommendation.route import RouteEstimate, RoutingProvider
from vayca_agent.services.execution_trace import record_trace, traced_execution

T = TypeVar("T")
Location = Annotated[str, Field(min_length=1, max_length=500)]


class TravelTools:
    """The host binds an authenticated user and existing providers; no network registry.

    The counter bounds facade operations. Search also passes the existing provider
    budget through to adapters, which own underlying request/retry accounting.
    """

    def __init__(
        self,
        *,
        user_id: UUID,
        places: PlaceProvider,
        routes: RoutingProvider,
        weather: WeatherProvider,
        flights: FlightProvider | None = None,
        max_calls: int = 20,
    ) -> None:
        if not isinstance(user_id, UUID):
            raise ValueError("host must bind a user UUID")
        if type(max_calls) is not int or not 1 <= max_calls <= 100:
            raise ValueError("max_calls must be between 1 and 100")
        self.user_id, self.places, self.routes = user_id, places, routes
        self.weather, self.flights = weather, flights
        self.remaining = max_calls

    async def _call(self, call: Callable[[], Awaitable[T]]) -> T:
        # No await before reservation: concurrent calls share the same bounded counter.
        if self.remaining <= 0:
            raise ValueError("Travel tool operation budget exhausted")
        self.remaining -= 1
        try:
            return await call()
        except Exception as error:
            # Provider error text may include credential-bearing URLs.
            raise ValueError(f"Travel provider unavailable ({type(error).__name__})") from None

    @traced_execution("places.search")
    @validate_call
    async def search_places(self, request: RecommendationRequest) -> list[Place]:
        if request.user_id not in {None, self.user_id} or any(
            user != self.user_id for user in request.participant_user_ids
        ):
            raise ValueError("Travel search principal mismatch")
        bounded = request.model_copy(
            update={
                "user_id": self.user_id,
                "provider_call_budget": min(request.provider_call_budget, max(1, self.remaining)),
            }
        )
        values = await self._call(lambda: self.places.search(bounded, limit=request.limit))
        result = [Place.model_validate(value) for value in values][: request.limit]
        record_trace("places.search", tool="search_places", result_count=len(result))
        return result

    @traced_execution("places.details")
    @validate_call
    async def get_place_details(self, place: Place) -> Place:
        return Place.model_validate(await self._call(lambda: self.places.details(place)))

    @traced_execution("places.hours")
    @validate_call
    async def get_opening_hours(self, place: Place) -> OpeningHours:
        refreshed = await self.get_place_details(place)
        # Unknown hours stay unknown; normalize_hours already handles freshness/closures.
        return normalize_hours(
            refreshed.opening_hours or refreshed.metadata.get("regular_opening_hours"),
            timezone=str(refreshed.metadata.get("timezone") or "UTC"),
            source=refreshed.provider,
        )

    @traced_execution("route.estimate")
    @validate_call
    async def get_route(
        self,
        origin: Location,
        destination: Location,
        mode: Annotated[str, Field(pattern="^(walking|driving|transit|cycling)$")] = "walking",
    ) -> RouteEstimate:
        value = await self._call(lambda: self.routes.route(origin, destination, travel_mode=mode))
        route = RouteEstimate.model_validate(value)
        if route.travel_mode != mode:
            raise ValueError("Provider returned a different travel mode")
        return route

    async def estimate_travel_time(
        self, origin: Location, destination: Location, mode: str = "walking"
    ) -> RouteEstimate:
        return await self.get_route(origin, destination, mode)

    @traced_execution("weather.get")
    @validate_call
    async def get_weather(
        self,
        latitude: Annotated[float, Field(ge=-90, le=90, allow_inf_nan=False)],
        longitude: Annotated[float, Field(ge=-180, le=180, allow_inf_nan=False)],
        at: AwareDatetime,
    ) -> WeatherForecast:
        return WeatherForecast.model_validate(
            await self._call(lambda: self.weather.forecast(latitude, longitude, at=at))
        )

    @traced_execution("flight.status")
    @validate_call
    async def get_flight_status(
        self,
        flight_number: Annotated[str, Field(min_length=1, max_length=20)],
        departure_date: date | None = None,
    ) -> FlightObservation | None:
        if self.flights is None:
            raise ValueError("Flight provider not configured")
        provider = self.flights
        result = await self._call(
            lambda: provider.observe(flight_number, departure_date=departure_date)
        )
        return FlightObservation.model_validate(result) if result is not None else None


def create_mcp_server(tools: TravelTools) -> FastMCP:
    """Read-only local registration; host authentication/binding happens before construction."""
    server = FastMCP("VAYCA Travel Tools", json_response=True)
    annotations = ToolAnnotations(
        readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=True
    )
    for operation in (
        tools.search_places,
        tools.get_place_details,
        tools.get_opening_hours,
        tools.get_route,
        tools.estimate_travel_time,
        tools.get_weather,
    ):
        server.tool(annotations=annotations, structured_output=True)(operation)
    if tools.flights is not None:
        server.tool(annotations=annotations, structured_output=True)(tools.get_flight_status)
    return server
