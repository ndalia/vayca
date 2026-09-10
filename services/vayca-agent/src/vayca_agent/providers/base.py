"""Async protocols for external providers; implementations live elsewhere."""

from datetime import date, datetime
from typing import Protocol

from vayca_agent.domain.actions import ProposedAction
from vayca_agent.domain.providers import (
    ExecutionResult,
    FlightObservation,
    RouteEstimate,
    SearchResult,
    StoredObject,
    WeatherForecast,
)


class FlightProvider(Protocol):
    async def observe(
        self,
        flight_number: str,
        *,
        departure_date: date | None = None,
    ) -> FlightObservation | None:
        """Return the latest observation, if the provider has one."""


class WeatherProvider(Protocol):
    async def forecast(
        self,
        latitude: float,
        longitude: float,
        *,
        at: datetime,
    ) -> WeatherForecast:
        """Return weather for a location and instant."""


class WeatherLocationProvider(Protocol):
    async def get_weather(
        self,
        location: str,
        *,
        date: date | None = None,
        days: int = 1,
    ) -> WeatherForecast:
        """Return current and forecast weather for a human-readable location."""


class SearchProvider(Protocol):
    async def search(self, query: str, *, limit: int = 5) -> list[SearchResult]:
        """Return bounded search results."""


class MapsProvider(Protocol):
    verified: bool

    async def route(
        self,
        origin: str,
        destination: str,
        *,
        departure_at: datetime | None = None,
    ) -> RouteEstimate:
        """Estimate travel between two locations."""


class StorageProvider(Protocol):
    async def put(self, key: str, content: bytes, *, content_type: str) -> StoredObject:
        """Store private content and return its provider-neutral record."""

    async def get(self, key: str) -> bytes | None:
        """Read private content by storage key."""


class ActionExecutor(Protocol):
    async def execute(
        self,
        action: ProposedAction,
        *,
        idempotency_key: str,
    ) -> ExecutionResult:
        """Execute a permitted action exactly once per idempotency key."""
