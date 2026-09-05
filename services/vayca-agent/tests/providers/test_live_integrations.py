from __future__ import annotations

from datetime import UTC, date, datetime

import httpx
import pytest

from vayca_agent.domain.providers import FlightObservation, WeatherForecast
from vayca_agent.providers.aerodatabox import AeroDataBoxProvider
from vayca_agent.providers.errors import ProviderError
from vayca_agent.providers.weatherapi import WeatherAPIProvider
from vayca_agent.services.flight import FlightService, compare_flight_statuses
from vayca_agent.services.weather import WeatherService


def weather_payload() -> dict[str, object]:
    return {
        "location": {
            "name": "Barcelona",
            "region": "Catalonia",
            "country": "Spain",
            "lat": 41.39,
            "lon": 2.16,
            "tz_id": "Europe/Madrid",
        },
        "current": {
            "last_updated": "2026-09-03 12:00",
            "temp_c": 23.5,
            "temp_f": 74.3,
            "feelslike_c": 24.0,
            "feelslike_f": 75.2,
            "condition": {"text": "Light rain", "code": 1183},
            "humidity": 72,
            "wind_kph": 12.0,
            "wind_mph": 7.5,
            "precip_mm": 0.4,
            "uv": 3.0,
        },
        "forecast": {
            "forecastday": [
                {
                    "date": "2026-09-03",
                    "day": {
                        "maxtemp_c": 25.0,
                        "maxtemp_f": 77.0,
                        "mintemp_c": 18.0,
                        "mintemp_f": 64.4,
                        "daily_chance_of_rain": 70,
                        "totalprecip_mm": 3.2,
                        "condition": {"text": "Patchy rain", "code": 1063},
                    },
                    "astro": {"sunrise": "07:25 AM", "sunset": "08:12 PM"},
                    "hour": [
                        {
                            "time": "2026-09-03 13:00",
                            "temp_c": 24.0,
                            "temp_f": 75.2,
                            "chance_of_rain": 80,
                            "precip_mm": 0.6,
                            "humidity": 70,
                            "wind_kph": 11.0,
                            "condition": {"text": "Light rain", "code": 1183},
                        }
                    ],
                }
            ]
        },
    }


@pytest.mark.asyncio
async def test_weatherapi_normalizes_current_daily_and_hourly_data() -> None:
    async def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path.endswith("/forecast.json")
        assert request.url.params["key"] == "weather-secret"
        assert request.url.params["q"] == "Barcelona"
        assert request.url.params["days"] == "1"
        return httpx.Response(200, json=weather_payload())

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        forecast = await WeatherAPIProvider("weather-secret", client=client).get_weather(
            "Barcelona"
        )

    assert forecast.location is not None
    assert forecast.location.name == "Barcelona"
    assert forecast.current is not None
    assert forecast.current.temperature_c == 23.5
    assert forecast.daily_forecasts[0].rain_probability_percent == 70
    assert forecast.hourly_forecasts[0].timestamp == datetime(2026, 9, 3, 11, tzinfo=UTC)
    assert forecast.provider == "weatherapi"
    assert forecast.fetched_at is not None


@pytest.mark.asyncio
async def test_weatherapi_uses_provider_iata_syntax_for_airport_codes() -> None:
    async def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.params["q"] == "iata:SEA"
        return httpx.Response(200, json=weather_payload())

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        await WeatherAPIProvider("weather-secret", client=client).get_weather("SEA")


@pytest.mark.asyncio
async def test_weatherapi_maps_invalid_location_and_timeout() -> None:
    async def invalid_handler(request: httpx.Request) -> httpx.Response:
        del request
        return httpx.Response(400, json={"error": {"code": 1006}})

    async with httpx.AsyncClient(transport=httpx.MockTransport(invalid_handler)) as client:
        with pytest.raises(ProviderError, match="No weather location") as error:
            await WeatherAPIProvider("secret", client=client).get_weather("not-a-place")
    assert error.value.code == "INVALID_LOCATION"
    assert error.value.retryable is False

    attempts = 0

    async def timeout_handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        raise httpx.ReadTimeout("timed out", request=request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(timeout_handler)) as client:
        with pytest.raises(ProviderError) as error:
            await WeatherAPIProvider("secret", client=client).get_weather("Paris")
    assert attempts == 2
    assert error.value.code == "PROVIDER_TIMEOUT"
    assert error.value.retryable is True


@pytest.mark.asyncio
async def test_weatherapi_maps_credentials_quota_and_malformed_responses() -> None:
    async def auth_handler(request: httpx.Request) -> httpx.Response:
        del request
        return httpx.Response(401, json={"error": {"code": 2006}})

    async with httpx.AsyncClient(transport=httpx.MockTransport(auth_handler)) as client:
        with pytest.raises(ProviderError) as auth_error:
            await WeatherAPIProvider("secret", client=client).get_weather("Paris")
    assert auth_error.value.code == "INVALID_CREDENTIALS"

    async def quota_handler(request: httpx.Request) -> httpx.Response:
        del request
        return httpx.Response(429)

    async with httpx.AsyncClient(transport=httpx.MockTransport(quota_handler)) as client:
        with pytest.raises(ProviderError) as quota_error:
            await WeatherAPIProvider("secret", client=client).get_weather("Paris")
    assert quota_error.value.code == "QUOTA_EXCEEDED"

    async def malformed_handler(request: httpx.Request) -> httpx.Response:
        del request
        return httpx.Response(200, json={"location": {}})

    async with httpx.AsyncClient(transport=httpx.MockTransport(malformed_handler)) as client:
        with pytest.raises(ProviderError) as malformed_error:
            await WeatherAPIProvider("secret", client=client).get_weather("Paris")
    assert malformed_error.value.code == "MALFORMED_PROVIDER_RESPONSE"


def flight_payload(status: str = "Delayed") -> list[dict[str, object]]:
    return [
        {
            "number": "DL435",
            "callSign": "DAL435",
            "status": status,
            "codeshareStatus": "IsOperator",
            "lastUpdatedUtc": "2026-09-04T15:00:00Z",
            "airline": {"name": "Delta Air Lines", "iata": "DL", "icao": "DAL"},
            "aircraft": {"model": "Airbus A321", "reg": "N123DL"},
            "departure": {
                "airport": {
                    "iata": "SFO",
                    "icao": "KSFO",
                    "name": "San Francisco International",
                    "municipalityName": "San Francisco",
                },
                "scheduledTime": {
                    "utc": "2026-09-04T15:00:00Z",
                    "local": "2026-09-04T08:00:00-07:00",
                },
                "revisedTime": {
                    "utc": "2026-09-04T15:35:00Z",
                    "local": "2026-09-04T08:35:00-07:00",
                },
                "terminal": "2",
                "gate": "B12",
                "checkInDesk": "5-8",
                "quality": ["Live"],
            },
            "arrival": {
                "airport": {
                    "iata": "JFK",
                    "icao": "KJFK",
                    "name": "John F Kennedy International",
                    "municipalityName": "New York",
                },
                "scheduledTime": {
                    "utc": "2026-09-04T23:00:00Z",
                    "local": "2026-09-04T19:00:00-04:00",
                },
                "revisedTime": {
                    "utc": "2026-09-05T00:00:00Z",
                    "local": "2026-09-04T20:00:00-04:00",
                },
                "terminal": "4",
                "gate": "A4",
                "baggageBelt": "7",
                "quality": ["Live"],
            },
        }
    ]


@pytest.mark.asyncio
async def test_aerodatabox_normalizes_delays_gates_baggage_and_aircraft() -> None:
    async def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/flights/Number/DL435/2026-09-04"
        assert request.url.params["dateLocalRole"] == "Departure"
        assert request.headers["x-rapidapi-key"] == "flight-secret"
        assert request.headers["x-rapidapi-host"] == "aerodatabox.p.rapidapi.com"
        return httpx.Response(200, json=flight_payload())

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        observation = await AeroDataBoxProvider("flight-secret", client=client).observe(
            "DL 435", departure_date=date(2026, 9, 4)
        )

    assert observation is not None
    assert observation.flight_number == "DL435"
    assert observation.status == "delayed"
    assert observation.delay_minutes == 60
    assert observation.origin_airport == "SFO"
    assert observation.destination_airport == "JFK"
    assert observation.departure_terminal == "2"
    assert observation.departure_gate == "B12"
    assert observation.departure_check_in_desk == "5-8"
    assert observation.arrival_baggage_belt == "7"
    assert observation.aircraft_model == "Airbus A321"
    assert observation.aircraft_registration == "N123DL"
    assert observation.provider == "aerodatabox"


@pytest.mark.asyncio
async def test_aerodatabox_maps_cancelled_not_found_and_multiple_matches() -> None:
    async def cancelled_handler(request: httpx.Request) -> httpx.Response:
        del request
        return httpx.Response(200, json=flight_payload("Canceled"))

    async with httpx.AsyncClient(transport=httpx.MockTransport(cancelled_handler)) as client:
        cancelled = await AeroDataBoxProvider("secret", client=client).observe(
            "DL435", departure_date=date(2026, 9, 4)
        )
    assert cancelled is not None
    assert cancelled.status == "cancelled"
    assert cancelled.cancelled is True

    async def empty_handler(request: httpx.Request) -> httpx.Response:
        del request
        return httpx.Response(204)

    async with httpx.AsyncClient(transport=httpx.MockTransport(empty_handler)) as client:
        assert (
            await AeroDataBoxProvider("secret", client=client).observe(
                "DL435", departure_date=date(2026, 9, 4)
            )
            is None
        )

    candidates = flight_payload() + [
        {**flight_payload()[0], "departure": {**flight_payload()[0]["departure"], "gate": "C3"}}
    ]

    async def multiple_handler(request: httpx.Request) -> httpx.Response:
        del request
        return httpx.Response(200, json=candidates)

    async with httpx.AsyncClient(transport=httpx.MockTransport(multiple_handler)) as client:
        with pytest.raises(ProviderError) as error:
            await AeroDataBoxProvider("secret", client=client).observe(
                "DL435", departure_date=date(2026, 9, 4)
            )
    assert error.value.code == "MULTIPLE_MATCHES"
    assert len(error.value.details["candidates"]) == 2


@pytest.mark.asyncio
async def test_aerodatabox_maps_provider_error_and_retries_timeout() -> None:
    async def provider_error_handler(request: httpx.Request) -> httpx.Response:
        del request
        return httpx.Response(500)

    async with httpx.AsyncClient(transport=httpx.MockTransport(provider_error_handler)) as client:
        with pytest.raises(ProviderError) as provider_error:
            await AeroDataBoxProvider("secret", client=client).observe("DL435")
    assert provider_error.value.code == "PROVIDER_TEMPORARILY_UNAVAILABLE"
    assert provider_error.value.retryable is True

    attempts = 0

    async def timeout_handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        raise httpx.ReadTimeout("timed out", request=request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(timeout_handler)) as client:
        with pytest.raises(ProviderError) as timeout_error:
            await AeroDataBoxProvider("secret", client=client).observe("DL435")
    assert attempts == 2
    assert timeout_error.value.code == "PROVIDER_TIMEOUT"

    async def malformed_handler(request: httpx.Request) -> httpx.Response:
        del request
        return httpx.Response(200, json=[{}])

    async with httpx.AsyncClient(transport=httpx.MockTransport(malformed_handler)) as client:
        with pytest.raises(ProviderError) as malformed_error:
            await AeroDataBoxProvider("secret", client=client).observe("DL435")
    assert malformed_error.value.code == "MALFORMED_PROVIDER_RESPONSE"


@pytest.mark.asyncio
async def test_services_cache_and_compare_normalized_statuses() -> None:
    class Weather:
        name = "weatherapi"
        calls = 0

        async def get_weather(self, location: str, *, date=None, days=1) -> WeatherForecast:
            self.calls += 1
            return WeatherForecast(
                latitude=1,
                longitude=2,
                forecast_at=datetime(2026, 9, 3, tzinfo=UTC),
                summary=location,
                source=self.name,
            )

    weather_provider = Weather()
    weather_service = WeatherService(weather_provider)
    first = await weather_service.get_weather("Paris")
    second = await weather_service.get_weather(" paris ")
    assert first == second
    assert weather_provider.calls == 1

    class Flight:
        name = "aerodatabox"
        calls = 0

        async def observe(self, flight_number: str, *, departure_date=None):
            self.calls += 1
            return FlightObservation(
                flight_number=flight_number,
                observed_at=datetime(2026, 9, 3, tzinfo=UTC),
                status="delayed",
                departure_gate="B12",
                delay_minutes=55,
                source=self.name,
            )

    flight_provider = Flight()
    flight_service = FlightService(flight_provider)
    await flight_service.get_flight_status("DL", "435", date(2026, 9, 4))
    await flight_service.get_flight_status_by_identifier("DL435", departure_date="2026-09-04")
    assert flight_provider.calls == 1

    previous = FlightObservation(
        flight_number="DL435",
        observed_at=datetime(2026, 9, 3, tzinfo=UTC),
        status="delayed",
        departure_gate="B7",
        delay_minutes=20,
        source="fixture",
    )
    current = FlightObservation(
        flight_number="DL435",
        observed_at=datetime(2026, 9, 3, 1, tzinfo=UTC),
        status="delayed",
        departure_gate="B12",
        delay_minutes=55,
        source="fixture",
    )
    events = compare_flight_statuses(previous, current)
    assert {event["type"] for event in events} == {"GATE_CHANGED", "DELAY_INCREASED"}

    assigned = current.model_copy(
        update={
            "departure_gate": None,
            "estimated_arrival_at": datetime(2026, 9, 5, 1, tzinfo=UTC),
        }
    )
    assignment_events = compare_flight_statuses(previous, assigned)
    assert {event["type"] for event in assignment_events} == {
        "GATE_CHANGED",
        "ARRIVAL_ESTIMATE_CHANGED",
        "DELAY_INCREASED",
    }
