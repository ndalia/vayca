"""WeatherAPI.com forecast adapter."""

from __future__ import annotations

import asyncio
import re
import time
from collections.abc import Mapping
from datetime import UTC, datetime
from datetime import date as Date
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import httpx
from pydantic import SecretStr, ValidationError

from vayca_agent.domain.providers import (
    WeatherCurrent,
    WeatherDailyForecast,
    WeatherForecast,
    WeatherHourlyForecast,
    WeatherLocation,
)
from vayca_agent.logging import get_logger, log_request

from .errors import ProviderError

WEATHERAPI_BASE_URL = "https://api.weatherapi.com/v1"
_logger = get_logger("vayca.providers.weatherapi")


class WeatherAPIProvider:
    """Resolve a human-readable location and return normalized weather."""

    name = "weatherapi"

    def __init__(
        self,
        api_key: str | SecretStr,
        *,
        client: httpx.AsyncClient | None = None,
        base_url: str = WEATHERAPI_BASE_URL,
        timeout: float = 15.0,
    ) -> None:
        key = api_key.get_secret_value() if isinstance(api_key, SecretStr) else api_key
        if not key.strip():
            raise ValueError("WeatherAPI API key is required")
        self._api_key = key
        self._client = client or httpx.AsyncClient(timeout=timeout)
        self._owns_client = client is None
        self._base_url = base_url.rstrip("/")

    async def get_weather(
        self,
        location: str,
        *,
        date: Date | None = None,
        days: int = 1,
    ) -> WeatherForecast:
        query = location.strip()
        if not query:
            raise ValueError("weather location is required")
        if re.fullmatch(r"[A-Za-z]{3}", query):
            query = f"iata:{query.upper()}"
        if not 1 <= days <= 14:
            raise ValueError("weather forecast days must be between 1 and 14")
        today = Date.today()
        if date is not None and date < today:
            raise ProviderError(
                "DATE_OUTSIDE_SUPPORTED_RANGE",
                "WeatherAPI forecast history is not available for past dates.",
            )
        requested_days = max(days, (date - today).days + 1) if date is not None else days
        if requested_days > 14:
            raise ProviderError(
                "DATE_OUTSIDE_SUPPORTED_RANGE",
                "WeatherAPI forecasts are available for up to 14 days.",
            )
        payload = await self._request(
            params={
                "key": self._api_key,
                "q": query,
                "days": requested_days,
                "aqi": "no",
                "alerts": "no",
            }
        )
        try:
            return _forecast(payload, target_date=date, provider=self.name)
        except ProviderError:
            raise
        except ValidationError as exc:
            raise ProviderError(
                "MALFORMED_PROVIDER_RESPONSE",
                "The weather provider returned invalid forecast data.",
            ) from exc

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    async def _request(self, *, params: Mapping[str, str | int]) -> Mapping[str, Any]:
        started = time.perf_counter()
        for attempt in range(2):
            try:
                response = await self._client.get(f"{self._base_url}/forecast.json", params=params)
            except httpx.TimeoutException as exc:
                if attempt == 0:
                    await asyncio.sleep(0.1)
                    continue
                _provider_log(False, None, started)
                raise ProviderError(
                    "PROVIDER_TIMEOUT",
                    "Weather information is temporarily unavailable.",
                    retryable=True,
                ) from exc
            except httpx.HTTPError as exc:
                if attempt == 0:
                    await asyncio.sleep(0.1)
                    continue
                _provider_log(False, None, started)
                raise ProviderError(
                    "PROVIDER_TEMPORARILY_UNAVAILABLE",
                    "Weather information is temporarily unavailable.",
                    retryable=True,
                ) from exc

            status_code = response.status_code
            if status_code in {401, 403}:
                _provider_log(False, status_code, started)
                raise ProviderError(
                    "INVALID_CREDENTIALS",
                    "Weather provider credentials were rejected.",
                    status_code=status_code,
                )
            if status_code == 429:
                _provider_log(False, status_code, started)
                raise ProviderError(
                    "QUOTA_EXCEEDED",
                    "Weather provider quota has been exceeded.",
                    retryable=True,
                    status_code=status_code,
                )
            if status_code >= 500:
                if attempt == 0:
                    await asyncio.sleep(0.1)
                    continue
                _provider_log(False, status_code, started)
                raise ProviderError(
                    "PROVIDER_TEMPORARILY_UNAVAILABLE",
                    "Weather information is temporarily unavailable.",
                    retryable=True,
                    status_code=status_code,
                )
            if not response.is_success:
                try:
                    error_payload = response.json()
                except ValueError:
                    error_payload = None
                error = error_payload.get("error") if isinstance(error_payload, Mapping) else None
                if isinstance(error, Mapping) and error.get("code") == 1006:
                    _provider_log(False, status_code, started)
                    raise ProviderError(
                        "INVALID_LOCATION",
                        "No weather location matched that search.",
                        status_code=status_code,
                    )
                _provider_log(False, status_code, started)
                raise ProviderError(
                    "PROVIDER_ERROR",
                    "The weather provider rejected the request.",
                    status_code=status_code,
                )
            try:
                payload = response.json()
            except ValueError as exc:
                _provider_log(False, status_code, started)
                raise ProviderError(
                    "MALFORMED_PROVIDER_RESPONSE",
                    "The weather provider returned an invalid response.",
                    status_code=status_code,
                ) from exc
            if not isinstance(payload, Mapping):
                _provider_log(False, status_code, started)
                raise ProviderError(
                    "MALFORMED_PROVIDER_RESPONSE",
                    "The weather provider returned an invalid response.",
                    status_code=status_code,
                )
            error = payload.get("error")
            if isinstance(error, Mapping):
                provider_code = error.get("code")
                if provider_code == 1006:
                    code = "INVALID_LOCATION"
                    message = "No weather location matched that search."
                elif provider_code in {1002, 2006, 2007, 2008, 2009}:
                    code = "INVALID_CREDENTIALS"
                    message = "Weather provider credentials were rejected."
                else:
                    code = "PROVIDER_ERROR"
                    message = "The weather provider rejected the request."
                _provider_log(False, status_code, started)
                raise ProviderError(code, message, status_code=status_code)
            _provider_log(True, status_code, started)
            return payload
        raise AssertionError("weather provider retry loop did not return")


def _forecast(
    payload: Mapping[str, Any], *, target_date: Date | None, provider: str
) -> WeatherForecast:
    location_data = _mapping(payload.get("location"))
    current_data = _mapping(payload.get("current"))
    forecast_data = _mapping(payload.get("forecast"))
    latitude = _float(location_data.get("lat"))
    longitude = _float(location_data.get("lon"))
    forecast_days = forecast_data.get("forecastday")
    if latitude is None or longitude is None or not isinstance(forecast_days, list):
        raise ProviderError(
            "MALFORMED_PROVIDER_RESPONSE",
            "The weather provider returned incomplete location or forecast data.",
        )
    timezone = _timezone(location_data.get("tz_id"))
    location = WeatherLocation(
        name=_required_text(location_data.get("name"), "location name"),
        region=_text(location_data.get("region")),
        country=_text(location_data.get("country")),
        latitude=latitude,
        longitude=longitude,
        timezone=_text(location_data.get("tz_id")),
    )
    current = _current(current_data, timezone)
    daily = [_daily(item) for item in forecast_days if isinstance(item, Mapping)]
    hourly: list[WeatherHourlyForecast] = []
    for item in forecast_days:
        if not isinstance(item, Mapping):
            continue
        hours = item.get("hour")
        if not isinstance(hours, list):
            continue
        for hour in hours:
            if isinstance(hour, Mapping):
                parsed = _hourly(hour, timezone)
                if parsed is not None:
                    hourly.append(parsed)
    selected = next((item for item in daily if item.date == target_date), None)
    summary = (
        selected.condition
        if selected is not None and selected.condition
        else (current.condition if current is not None else None)
        or (daily[0].condition if daily and daily[0].condition else None)
        or "weather conditions"
    )
    current_temperature = current.temperature_c if current is not None else None
    temperature = (
        current_temperature
        if target_date is None or target_date == Date.today()
        else (selected.high_c if selected is not None else None)
    )
    probability = selected.rain_probability_percent if selected is not None else None
    if probability is None and daily:
        probability = daily[0].rain_probability_percent
    forecast_at = (
        current.observed_at
        if current is not None and current.observed_at is not None
        else (hourly[0].timestamp if hourly else datetime.now(UTC))
    )
    return WeatherForecast(
        latitude=latitude,
        longitude=longitude,
        forecast_at=forecast_at,
        summary=summary,
        temperature_c=temperature,
        precipitation_probability=(probability / 100 if probability is not None else None),
        source=provider,
        location=location,
        current=current,
        daily_forecasts=daily,
        hourly_forecasts=hourly,
        provider=provider,
        fetched_at=datetime.now(UTC),
    )


def _current(value: Mapping[str, Any], timezone: ZoneInfo) -> WeatherCurrent | None:
    if not value:
        return None
    condition = _mapping(value.get("condition"))
    return WeatherCurrent(
        temperature_c=_float(value.get("temp_c")),
        temperature_f=_float(value.get("temp_f")),
        feels_like_c=_float(value.get("feelslike_c")),
        feels_like_f=_float(value.get("feelslike_f")),
        condition=_text(condition.get("text")),
        condition_code=_int(condition.get("code")),
        humidity_percent=_int(value.get("humidity")),
        wind_kph=_float(value.get("wind_kph")),
        wind_mph=_float(value.get("wind_mph")),
        precipitation_mm=_float(value.get("precip_mm")),
        uv_index=_float(value.get("uv")),
        observed_at=_datetime(value.get("last_updated"), timezone),
    )


def _daily(value: Mapping[str, Any]) -> WeatherDailyForecast:
    day = _mapping(value.get("day"))
    condition = _mapping(day.get("condition"))
    astro = _mapping(value.get("astro"))
    raw_date = value.get("date")
    try:
        parsed_date = Date.fromisoformat(str(raw_date))
    except ValueError as exc:
        raise ProviderError(
            "MALFORMED_PROVIDER_RESPONSE",
            "The weather provider returned an invalid forecast date.",
        ) from exc
    return WeatherDailyForecast(
        date=parsed_date,
        high_c=_float(day.get("maxtemp_c")),
        high_f=_float(day.get("maxtemp_f")),
        low_c=_float(day.get("mintemp_c")),
        low_f=_float(day.get("mintemp_f")),
        condition=_text(condition.get("text")),
        rain_probability_percent=_int(day.get("daily_chance_of_rain")),
        precipitation_mm=_float(day.get("totalprecip_mm")),
        sunrise=_text(astro.get("sunrise")),
        sunset=_text(astro.get("sunset")),
    )


def _hourly(value: Mapping[str, Any], timezone: ZoneInfo) -> WeatherHourlyForecast | None:
    timestamp = _datetime(value.get("time"), timezone)
    if timestamp is None:
        return None
    condition = _mapping(value.get("condition"))
    return WeatherHourlyForecast(
        timestamp=timestamp,
        temperature_c=_float(value.get("temp_c")),
        temperature_f=_float(value.get("temp_f")),
        condition=_text(condition.get("text")),
        condition_code=_int(condition.get("code")),
        rain_probability_percent=_int(value.get("chance_of_rain")),
        precipitation_mm=_float(value.get("precip_mm")),
        humidity_percent=_int(value.get("humidity")),
        wind_kph=_float(value.get("wind_kph")),
    )


def _datetime(value: Any, timezone: ZoneInfo) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        parsed = parsed.replace(tzinfo=timezone)
    return parsed.astimezone(UTC)


def _timezone(value: Any) -> ZoneInfo:
    try:
        return ZoneInfo(str(value))
    except (ZoneInfoNotFoundError, TypeError):
        return ZoneInfo("UTC")


def _required_text(value: Any, label: str) -> str:
    text = _text(value)
    if not text:
        raise ProviderError("MALFORMED_PROVIDER_RESPONSE", f"The provider omitted {label}.")
    return text


def _text(value: Any) -> str | None:
    return str(value).strip() if value not in (None, "") else None


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _float(value: Any) -> float | None:
    try:
        return float(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def _int(value: Any) -> int | None:
    try:
        return round(float(value)) if value is not None else None
    except (TypeError, ValueError):
        return None


def _provider_log(success: bool, status_code: int | None, started: float) -> None:
    log_request(
        _logger,
        "provider_request",
        provider="weatherapi",
        operation="get_weather",
        success=success,
        status_code=status_code or "network",
        latency_ms=round((time.perf_counter() - started) * 1000),
    )


WeatherAPIWeatherProvider = WeatherAPIProvider
WeatherAPIError = ProviderError

__all__ = [
    "WEATHERAPI_BASE_URL",
    "WeatherAPIError",
    "WeatherAPIProvider",
    "WeatherAPIWeatherProvider",
]
