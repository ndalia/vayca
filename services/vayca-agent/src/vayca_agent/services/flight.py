"""Provider-independent flight status service and change comparison."""

from __future__ import annotations

import re
from collections.abc import Callable
from datetime import UTC, datetime
from datetime import date as Date

from vayca_agent.domain.providers import FlightObservation
from vayca_agent.logging import get_logger, log_request
from vayca_agent.providers.base import FlightProvider
from vayca_agent.providers.errors import ProviderError

from .cache import TTLCache

_FLIGHT_IDENTIFIER = re.compile(r"^([A-Za-z]{2,3})\s*[- ]?\s*(\d{1,4})$")
_logger = get_logger("vayca.services.flight")


class FlightService:
    """Expose stable flight lookup semantics independent of the aviation API."""

    def __init__(
        self,
        provider: FlightProvider,
        *,
        cache: TTLCache[FlightObservation | None] | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self.provider = provider
        self._cache = cache or TTLCache()
        self._clock = clock or (lambda: datetime.now(UTC))

    async def get_flight_status(
        self,
        airline_code: str,
        flight_number: str,
        departure_date: Date | str,
    ) -> FlightObservation | None:
        identifier = _parse_identifier(f"{airline_code}{flight_number}")
        target_date = _coerce_date(departure_date)
        key = f"{identifier}:{target_date.isoformat()}"
        hit, value = self._cache.get(key)
        log_request(
            _logger,
            "provider_cache",
            provider=getattr(self.provider, "name", "unknown"),
            operation="get_flight_status",
            hit=hit,
        )
        if hit:
            return value
        try:
            result = await self.provider.observe(identifier, departure_date=target_date)
        except ProviderError:
            raise
        except ValueError as exc:
            raise ProviderError("INVALID_FLIGHT", "Flight identifier or date is invalid.") from exc
        except Exception as exc:
            raise ProviderError(
                "PROVIDER_TEMPORARILY_UNAVAILABLE",
                "Live flight information is temporarily unavailable.",
                retryable=True,
            ) from exc
        if result is not None and not isinstance(result, FlightObservation):
            raise ProviderError(
                "MALFORMED_PROVIDER_RESPONSE",
                "The flight provider returned an invalid result.",
            )
        self._cache.put(key, result, _flight_ttl(target_date, self._clock()))
        return result

    async def get_flight_status_by_identifier(
        self,
        flight: str,
        *,
        departure_date: Date | str,
    ) -> FlightObservation | None:
        airline_code, flight_number = _split_identifier(flight)
        return await self.get_flight_status(airline_code, flight_number, departure_date)


def compare_flight_statuses(
    previous: FlightObservation | None,
    current: FlightObservation | None,
) -> list[dict[str, object]]:
    """Return bounded change events for a future monitor without scheduling it."""

    if previous is None or current is None:
        return []
    events: list[dict[str, object]] = []
    for event_type, field in (
        ("GATE_CHANGED", "departure_gate"),
        ("TERMINAL_CHANGED", "departure_terminal"),
        ("BAGGAGE_BELT_CHANGED", "arrival_baggage_belt"),
    ):
        before, after = getattr(previous, field), getattr(current, field)
        if before != after and (before or after):
            events.append({"type": event_type, "previous": before, "current": after})
    if (
        previous.delay_minutes is not None
        and current.delay_minutes is not None
        and current.delay_minutes > previous.delay_minutes
    ):
        events.append(
            {
                "type": "DELAY_INCREASED",
                "previousDelayMinutes": previous.delay_minutes,
                "currentDelayMinutes": current.delay_minutes,
            }
        )
    if previous.estimated_arrival_at != current.estimated_arrival_at and (
        previous.estimated_arrival_at is not None or current.estimated_arrival_at is not None
    ):
        events.append(
            {
                "type": "ARRIVAL_ESTIMATE_CHANGED",
                "previous": previous.estimated_arrival_at,
                "current": current.estimated_arrival_at,
            }
        )
    previous_cancelled = previous.cancelled or "cancel" in previous.status.casefold()
    current_cancelled = current.cancelled or "cancel" in current.status.casefold()
    if not previous_cancelled and current_cancelled:
        events.append({"type": "CANCELLED"})
    previous_diverted = previous.diverted or "divert" in previous.status.casefold()
    current_diverted = current.diverted or "divert" in current.status.casefold()
    if not previous_diverted and current_diverted:
        events.append({"type": "DIVERTED"})
    return events


def _split_identifier(value: str) -> tuple[str, str]:
    match = _FLIGHT_IDENTIFIER.fullmatch(value.strip())
    if match is None:
        raise ValueError("flight must look like an airline code followed by digits")
    return match.group(1).upper(), match.group(2)


def _parse_identifier(value: str) -> str:
    airline, number = _split_identifier(value)
    return f"{airline}{number}"


def _coerce_date(value: Date | str) -> Date:
    if isinstance(value, Date):
        return value
    try:
        return Date.fromisoformat(value.strip())
    except (AttributeError, ValueError) as exc:
        raise ValueError("flight departure date must use YYYY-MM-DD") from exc


def _flight_ttl(departure_date: Date, now: datetime) -> int:
    departure_at = datetime.combine(departure_date, datetime.min.time(), tzinfo=UTC)
    delta_hours = (departure_at - now).total_seconds() / 3600
    if delta_hours > 24:
        return 2700
    if delta_hours > 6:
        return 1200
    if delta_hours > 0:
        return 300
    return 300


__all__ = ["FlightService", "compare_flight_statuses"]
