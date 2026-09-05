"""Open-Meteo weather adapter (no API key for the MVP)."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

import httpx

from vayca_agent.domain.providers import WeatherForecast

OPEN_METEO_BASE_URL = "https://api.open-meteo.com/v1/forecast"

_WEATHER_CODES = {
    0: "clear sky",
    1: "mainly clear",
    2: "partly cloudy",
    3: "overcast",
    45: "fog",
    48: "depositing rime fog",
    51: "light drizzle",
    53: "drizzle",
    55: "heavy drizzle",
    61: "light rain",
    63: "rain",
    65: "heavy rain",
    71: "light snow",
    73: "snow",
    75: "heavy snow",
    80: "light rain showers",
    81: "rain showers",
    82: "heavy rain showers",
    95: "thunderstorm",
    96: "thunderstorm with hail",
    99: "thunderstorm with heavy hail",
}


class OpenMeteoError(RuntimeError):
    """Raised when Open-Meteo returns an unusable response."""


class OpenMeteoWeatherProvider:
    name = "open-meteo"

    def __init__(
        self,
        *,
        client: httpx.AsyncClient | None = None,
        base_url: str = OPEN_METEO_BASE_URL,
        timeout: float = 15.0,
    ) -> None:
        self._client = client or httpx.AsyncClient(timeout=timeout)
        self._owns_client = client is None
        self._base_url = base_url

    async def forecast(
        self,
        latitude: float,
        longitude: float,
        *,
        at: datetime,
    ) -> WeatherForecast:
        response = await self._client.get(
            self._base_url,
            params={
                "latitude": latitude,
                "longitude": longitude,
                "current": "temperature_2m,weather_code",
                "hourly": "temperature_2m,precipitation_probability,weather_code",
                "forecast_days": 16,
                "timezone": "UTC",
            },
        )
        if not response.is_success:
            raise OpenMeteoError(f"Open-Meteo lookup failed with HTTP {response.status_code}")
        payload = response.json()
        if not isinstance(payload, Mapping):
            raise OpenMeteoError("Open-Meteo response was not an object")
        hourly = payload.get("hourly")
        hourly = hourly if isinstance(hourly, Mapping) else {}
        times = _timestamps(hourly.get("time"))
        index = (
            min(range(len(times)), key=lambda i: abs(times[i] - at.astimezone(UTC)))
            if times
            else None
        )
        current = payload.get("current")
        current = current if isinstance(current, Mapping) else {}
        code = (
            _number(hourly.get("weather_code"), index)
            if index is not None
            else _number_value(current.get("weather_code"))
        )
        temperature = (
            _number(hourly.get("temperature_2m"), index)
            if index is not None
            else _number_value(current.get("temperature_2m"))
        )
        precipitation = (
            _number(hourly.get("precipitation_probability"), index) if index is not None else None
        )
        return WeatherForecast(
            latitude=latitude,
            longitude=longitude,
            forecast_at=(times[index] if index is not None else at.astimezone(UTC)),
            summary=(
                _WEATHER_CODES.get(int(code), "weather conditions")
                if code is not None
                else "weather conditions"
            ),
            temperature_c=temperature,
            precipitation_probability=(precipitation / 100 if precipitation is not None else None),
            source=self.name,
            provider=self.name,
            fetched_at=datetime.now(UTC),
        )

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()


def _timestamps(value: object) -> list[datetime]:
    if not isinstance(value, list):
        return []
    result: list[datetime] = []
    for item in value:
        if not isinstance(item, str):
            continue
        try:
            parsed = datetime.fromisoformat(item.replace("Z", "+00:00"))
        except ValueError:
            continue
        result.append(
            parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed.astimezone(UTC)
        )
    return result


def _number(values: object, index: int | None) -> float | None:
    if not isinstance(values, list) or index is None or index >= len(values):
        return None
    return _number_value(values[index])


def _number_value(value: Any) -> float | None:
    return float(value) if isinstance(value, (int, float)) else None


__all__ = ["OPEN_METEO_BASE_URL", "OpenMeteoError", "OpenMeteoWeatherProvider"]
