"""Deterministic provider implementations for local runs and tests."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, date, datetime

from vayca_agent.domain.providers import (
    FlightObservation,
    RouteEstimate,
    SearchResult,
    WeatherForecast,
)


class FakeFlightProvider:
    """Return explicitly supplied observations and ``None`` for unknown flights."""

    name = "fake"

    def __init__(self, observations: Mapping[str, FlightObservation] | None = None) -> None:
        self.observations = {key.upper(): value for key, value in (observations or {}).items()}

    async def observe(
        self,
        flight_number: str,
        *,
        departure_date: date | None = None,
    ) -> FlightObservation | None:
        del departure_date
        return self.observations.get(flight_number.strip().upper())


class FakeWeatherProvider:
    """Return configured forecasts or a stable clear-weather fixture."""

    name = "fake"

    def __init__(
        self,
        forecasts: Mapping[tuple[float, float], WeatherForecast] | None = None,
    ) -> None:
        self.forecasts = dict(forecasts or {})

    async def forecast(
        self,
        latitude: float,
        longitude: float,
        *,
        at: datetime,
    ) -> WeatherForecast:
        configured = self.forecasts.get((latitude, longitude))
        if configured is not None:
            return configured
        return WeatherForecast(
            latitude=latitude,
            longitude=longitude,
            forecast_at=at,
            summary="clear",
            precipitation_probability=0,
            source=self.name,
        )


class FakeSearchProvider:
    """Return bounded, caller-supplied search fixtures without network access."""

    name = "fake"

    def __init__(self, results: Mapping[str, list[SearchResult]] | None = None) -> None:
        self.results = {query.casefold(): list(items) for query, items in (results or {}).items()}

    async def search(self, query: str, *, limit: int = 5) -> list[SearchResult]:
        if limit < 0:
            raise ValueError("search limit must be non-negative")
        return self.results.get(query.casefold(), [])[:limit]


class FakeMapsProvider:
    """Return configured routes or a stable local estimate."""

    name = "fake"
    verified = False

    def __init__(
        self,
        routes: Mapping[tuple[str, str], RouteEstimate] | None = None,
        *,
        default_duration_minutes: int = 30,
    ) -> None:
        if default_duration_minutes < 0:
            raise ValueError("default route duration must be non-negative")
        self.routes = {
            (origin, destination): route for (origin, destination), route in (routes or {}).items()
        }
        self.default_duration_minutes = default_duration_minutes

    async def route(
        self,
        origin: str,
        destination: str,
        *,
        departure_at: datetime | None = None,
    ) -> RouteEstimate:
        del departure_at
        configured = self.routes.get((origin, destination))
        if configured is not None:
            return configured
        return RouteEstimate(
            origin=origin,
            destination=destination,
            duration_minutes=self.default_duration_minutes,
            source=self.name,
        )


def utc_now() -> datetime:
    """Small fixture helper for tests that need an aware instant."""

    return datetime.now(UTC)


FakeFlight = FakeFlightProvider
FakeWeather = FakeWeatherProvider
FakeSearch = FakeSearchProvider
FakeMaps = FakeMapsProvider
