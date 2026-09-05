from __future__ import annotations

from datetime import UTC, date, datetime
from pathlib import Path
from uuid import uuid4

import httpx
import pytest

from vayca_agent.domain.actions import ProposedAction
from vayca_agent.domain.enums import ActionType
from vayca_agent.domain.providers import FlightObservation, SearchResult
from vayca_agent.providers.airlabs import AirLabsFlightProvider
from vayca_agent.providers.executor import SimulatedActionExecutor
from vayca_agent.providers.fake import (
    FakeFlightProvider,
    FakeMapsProvider,
    FakeSearchProvider,
    FakeWeatherProvider,
)
from vayca_agent.providers.flightaware import FlightAwareFlightProvider
from vayca_agent.providers.openmeteo import OpenMeteoWeatherProvider
from vayca_agent.providers.registry import build_provider_registry
from vayca_agent.providers.storage import LocalFilesystemStorage


@pytest.mark.asyncio
async def test_fake_providers_are_deterministic() -> None:
    observed = FlightObservation(
        flight_number="UA218",
        observed_at=datetime(2026, 9, 2, tzinfo=UTC),
        status="delayed",
        delay_minutes=30,
        source="fixture",
    )
    flight = FakeFlightProvider({"ua218": observed})
    weather = FakeWeatherProvider()
    search = FakeSearchProvider(
        {"hotel": [SearchResult(title="Hotel", url="https://example.test/hotel")]}
    )
    maps = FakeMapsProvider(default_duration_minutes=42)

    assert await flight.observe(" UA218 ") == observed
    forecast = await weather.forecast(41.9, -87.6, at=datetime(2026, 9, 2, tzinfo=UTC))
    assert forecast.summary == "clear"
    assert len(await search.search("HOTEL", limit=1)) == 1
    assert (await maps.route("A", "B")).duration_minutes == 42


@pytest.mark.asyncio
async def test_local_storage_and_simulated_execution_are_idempotent(tmp_path: Path) -> None:
    storage = LocalFilesystemStorage(tmp_path)
    stored = await storage.put("trip/ticket.txt", b"ticket", content_type="text/plain")

    assert stored.size_bytes == 6
    assert await storage.get("trip/ticket.txt") == b"ticket"
    assert await storage.get("missing.txt") is None
    with pytest.raises(ValueError):
        await storage.get("../outside.txt")

    action = ProposedAction(
        tenant_id=uuid4(),
        trip_id=uuid4(),
        action_type=ActionType.SEND_MESSAGE,
        title="Notify traveler",
        description="Send the approved itinerary update",
        idempotency_key="action-1",
    )
    executor = SimulatedActionExecutor()
    first = await executor.execute(action, idempotency_key="execution-1")
    second = await executor.execute(action, idempotency_key="execution-1")

    assert first == second
    assert first.external_reference is None
    assert first.status == "simulated"


def test_provider_registry_exposes_only_supported_defaults(tmp_path: Path) -> None:
    registry = build_provider_registry(storage_root=str(tmp_path))

    assert registry.flight.name == "fake"
    assert registry.weather.name == "fake"
    assert registry.search.name == "fake"
    assert registry.maps.name == "fake"
    assert registry.storage.name == "local"
    assert registry.executor.name == "simulated"


def test_provider_registry_can_select_free_weather_and_airlabs(tmp_path: Path) -> None:
    from vayca_agent.config import Settings

    registry = build_provider_registry(
        Settings(
            flight_provider="airlabs",
            airlabs_api_key="airlabs-test",
            weather_provider="open-meteo",
            local_storage_path=str(tmp_path),
        )
    )

    assert registry.flight.name == "airlabs"
    assert registry.weather.name == "open-meteo"


def test_provider_registry_can_select_live_weatherapi_and_aerodatabox(
    tmp_path: Path,
) -> None:
    from vayca_agent.config import Settings

    registry = build_provider_registry(
        Settings(
            flight_provider="aerodatabox",
            aerodatabox_api_key="flight-test",
            weather_provider="weatherapi",
            weatherapi_api_key="weather-test",
            local_storage_path=str(tmp_path),
        )
    )

    assert registry.flight.name == "aerodatabox"
    assert registry.weather.name == "weatherapi"


@pytest.mark.asyncio
async def test_flightaware_selects_local_departure_date_and_maps_operational_fields() -> None:
    async def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["x-apikey"] == "secret"
        assert request.url.params["max_pages"] == "1"
        return httpx.Response(
            200,
            json={
                "flights": [
                    {
                        "ident": "ASA1087",
                        "ident_iata": "AS1087",
                        "fa_flight_id": "ASA1087-20260903",
                        "status": "Scheduled",
                        "origin": {"code_iata": "SFO", "timezone": "America/Los_Angeles"},
                        "destination": {"code_iata": "SEA", "timezone": "America/Los_Angeles"},
                        "scheduled_out": "2026-09-04T01:00:00Z",
                        "estimated_out": "2026-09-04T01:10:00Z",
                        "scheduled_in": "2026-09-04T03:15:00Z",
                        "estimated_in": "2026-09-04T03:30:00Z",
                        "arrival_delay": 900,
                        "terminal_origin": "2",
                        "gate_origin": "D8",
                        "cancelled": False,
                        "diverted": False,
                    }
                ]
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        provider = FlightAwareFlightProvider("secret", client=client)
        observation = await provider.observe("AS 1087", departure_date=date(2026, 9, 3))

    assert observation is not None
    assert observation.flight_number == "AS1087"
    assert observation.origin_airport == "SFO"
    assert observation.destination_airport == "SEA"
    assert observation.departure_at == datetime(2026, 9, 4, 1, 10, tzinfo=UTC)
    assert observation.arrival_at == datetime(2026, 9, 4, 3, 30, tzinfo=UTC)
    assert observation.delay_minutes == 15
    assert observation.departure_gate == "D8"


@pytest.mark.asyncio
async def test_airlabs_maps_flight_information_fields() -> None:
    async def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path.endswith("/flight")
        assert request.url.params["flight_iata"] == "DL681"
        assert request.url.params["api_key"] == "secret"
        return httpx.Response(
            200,
            json={
                "flight_iata": "DL681",
                "flight_icao": "DAL681",
                "status": "en-route",
                "dep_iata": "SFO",
                "arr_iata": "ATL",
                "dep_time_utc": "2026-09-25 06:30",
                "arr_time_utc": "2026-09-25 11:05",
                "dep_estimated_utc": "2026-09-25 06:45",
                "arr_estimated_utc": "2026-09-25 11:20",
                "arr_delayed": 15,
                "dep_gate": "D8",
                "arr_gate": "B4",
                "updated": 1790316000,
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        provider = AirLabsFlightProvider("secret", client=client)
        observation = await provider.observe("DL 681", departure_date=date(2026, 9, 25))

    assert observation is not None
    assert observation.flight_number == "DL681"
    assert observation.origin_airport == "SFO"
    assert observation.destination_airport == "ATL"
    assert observation.departure_at == datetime(2026, 9, 25, 6, 45, tzinfo=UTC)
    assert observation.delay_minutes == 15
    assert observation.departure_gate == "D8"


@pytest.mark.asyncio
async def test_open_meteo_maps_nearest_hourly_forecast() -> None:
    async def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.params["hourly"] == (
            "temperature_2m,precipitation_probability,weather_code"
        )
        return httpx.Response(
            200,
            json={
                "hourly": {
                    "time": ["2026-09-03T18:00", "2026-09-03T19:00"],
                    "temperature_2m": [21.0, 22.5],
                    "precipitation_probability": [10, 40],
                    "weather_code": [1, 63],
                }
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        provider = OpenMeteoWeatherProvider(client=client)
        forecast = await provider.forecast(
            37.6,
            -122.4,
            at=datetime(2026, 9, 3, 18, 30, tzinfo=UTC),
        )

    assert forecast.summary == "mainly clear"
    assert forecast.temperature_c == 21.0
    assert forecast.precipitation_probability == 0.1


@pytest.mark.asyncio
async def test_flightaware_does_not_guess_when_requested_date_is_absent() -> None:
    async def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "flights": [
                    {
                        "ident_iata": "AS1087",
                        "status": "Arrived",
                        "origin": {"code_iata": "SFO", "timezone": "America/Los_Angeles"},
                        "destination": {"code_iata": "SEA"},
                        "scheduled_out": "2026-09-03T01:00:00Z",
                    }
                ]
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        provider = FlightAwareFlightProvider("secret", client=client)
        assert await provider.observe("AS1087", departure_date=date(2026, 9, 3)) is None
