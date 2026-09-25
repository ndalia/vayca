"""Provider-independent weather service used by agent tools and API routes."""

from __future__ import annotations

import math
from collections.abc import Callable
from datetime import UTC, datetime
from datetime import date as Date

from vayca_agent.domain.providers import WeatherForecast
from vayca_agent.logging import get_logger, log_request
from vayca_agent.providers.errors import ProviderError

from .cache import TTLCache

_logger = get_logger("vayca.services.weather")


class WeatherService:
    """Expose stable location/date semantics independent of weather vendor."""

    def __init__(
        self,
        provider: object,
        *,
        cache: TTLCache[WeatherForecast] | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self.provider = provider
        self._cache = cache or TTLCache()
        self._clock = clock or (lambda: datetime.now(UTC))

    async def get_weather(
        self,
        location: str,
        *,
        date: Date | str | None = None,
        days: int = 1,
    ) -> WeatherForecast:
        query = location.strip()
        if not query:
            raise ValueError("weather location is required")
        if len(query) > 300:
            raise ValueError("weather location must be 300 characters or fewer")
        if isinstance(days, bool) or not 1 <= days <= 14:
            raise ValueError("weather forecast days must be between 1 and 14")
        target_date = _coerce_date(date)
        key = f"{query.casefold()}:{target_date or ''}:{days}"
        hit, value = self._cache.get(key)
        log_request(
            _logger,
            "provider_cache",
            provider=getattr(self.provider, "name", "unknown"),
            operation="get_weather",
            hit=hit,
        )
        if hit and value is not None:
            return value
        getter = getattr(self.provider, "get_weather", None)
        if not callable(getter):
            raise ProviderError(
                "UNSUPPORTED_PROVIDER_OPERATION",
                "The configured weather provider does not support location lookups.",
            )
        try:
            result = await getter(query, date=target_date, days=days)
        except ProviderError:
            raise
        except ValueError:
            raise
        except Exception as exc:
            raise ProviderError(
                "PROVIDER_TEMPORARILY_UNAVAILABLE",
                "Weather information is temporarily unavailable.",
                retryable=True,
            ) from exc
        if not isinstance(result, WeatherForecast):
            raise ProviderError(
                "MALFORMED_PROVIDER_RESPONSE",
                "The weather provider returned an invalid result.",
            )
        # Forecasts are safe to reuse longer than current conditions.
        ttl = 900 if target_date is None else 2700
        self._cache.put(key, result, ttl)
        return result

    async def get_forecast(
        self,
        latitude: float,
        longitude: float,
        *,
        at: datetime | None = None,
    ) -> WeatherForecast:
        if (
            not math.isfinite(latitude)
            or not math.isfinite(longitude)
            or not -90 <= latitude <= 90
            or not -180 <= longitude <= 180
        ):
            raise ValueError("weather coordinates are outside valid ranges")
        target_at = at or self._clock()
        if target_at.tzinfo is None or target_at.utcoffset() is None:
            raise ValueError("weather forecast time must include a timezone")
        target_at = target_at.astimezone(UTC)
        key = f"coordinates:{latitude:.4f}:{longitude:.4f}:{target_at:%Y-%m-%dT%H}"
        hit, value = self._cache.get(key)
        log_request(
            _logger,
            "provider_cache",
            provider=getattr(self.provider, "name", "unknown"),
            operation="forecast",
            hit=hit,
        )
        if hit and value is not None:
            return value
        forecast = getattr(self.provider, "forecast", None)
        if not callable(forecast):
            raise ProviderError(
                "UNSUPPORTED_PROVIDER_OPERATION",
                "The configured weather provider does not support coordinate forecasts.",
            )
        try:
            result = await forecast(latitude, longitude, at=target_at)
        except ProviderError:
            raise
        except Exception as exc:
            raise ProviderError(
                "PROVIDER_TEMPORARILY_UNAVAILABLE",
                "Weather information is temporarily unavailable.",
                retryable=True,
            ) from exc
        if not isinstance(result, WeatherForecast):
            raise ProviderError(
                "MALFORMED_PROVIDER_RESPONSE",
                "The weather provider returned an invalid result.",
            )
        self._cache.put(key, result, 900)
        return result


def _coerce_date(value: Date | str | None) -> Date | None:
    if value is None or isinstance(value, Date):
        return value
    try:
        return Date.fromisoformat(value.strip())
    except (AttributeError, ValueError) as exc:
        raise ValueError("weather date must use YYYY-MM-DD") from exc


__all__ = ["WeatherService"]
