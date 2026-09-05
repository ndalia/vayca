"""FlightAware AeroAPI v4 adapter."""

from __future__ import annotations

import re
from collections.abc import Mapping
from datetime import UTC, date, datetime
from typing import Any
from urllib.parse import quote
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import httpx
from pydantic import SecretStr

from vayca_agent.domain.providers import FlightObservation

FLIGHTAWARE_BASE_URL = "https://aeroapi.flightaware.com/aeroapi"
_FLIGHT_IDENT = re.compile(r"^[A-Z0-9]{2,8}$")


class FlightAwareError(RuntimeError):
    """Raised when AeroAPI rejects or returns an invalid lookup."""


class FlightAwareFlightProvider:
    """Return one date-matched flight observation from AeroAPI."""

    name = "flightaware"

    def __init__(
        self,
        api_key: str | SecretStr,
        *,
        client: httpx.AsyncClient | None = None,
        base_url: str = FLIGHTAWARE_BASE_URL,
        timeout: float = 15.0,
    ) -> None:
        key = api_key.get_secret_value() if isinstance(api_key, SecretStr) else api_key
        if not key.strip():
            raise ValueError("FlightAware API key is required")
        self._api_key = key
        self._client = client or httpx.AsyncClient(timeout=timeout)
        self._owns_client = client is None
        self._base_url = base_url.rstrip("/")

    async def observe(
        self,
        flight_number: str,
        *,
        departure_date: date | None = None,
    ) -> FlightObservation | None:
        ident = re.sub(r"[\s-]+", "", flight_number).upper()
        if not _FLIGHT_IDENT.fullmatch(ident):
            raise ValueError("flight number must contain 2-8 letters or digits")
        response = await self._client.get(
            f"{self._base_url}/flights/{quote(ident, safe='')}",
            headers={"x-apikey": self._api_key, "Accept": "application/json"},
            params={"max_pages": 1},
        )
        if response.status_code == 404:
            return None
        if not response.is_success:
            raise FlightAwareError(f"FlightAware lookup failed with HTTP {response.status_code}")
        payload = response.json()
        flights = payload.get("flights") if isinstance(payload, Mapping) else None
        if not isinstance(flights, list):
            raise FlightAwareError("FlightAware response did not contain flights")
        candidates = [item for item in flights if isinstance(item, Mapping)]
        if departure_date is not None:
            candidates = [
                item for item in candidates if _departure_local_date(item) == departure_date
            ]
        return _observation(ident, candidates[0]) if candidates else None

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()


def _observation(ident: str, item: Mapping[str, Any]) -> FlightObservation:
    scheduled_out = _timestamp(item.get("scheduled_out"))
    estimated_out = _timestamp(item.get("estimated_out"))
    actual_out = _timestamp(item.get("actual_out"))
    scheduled_in = _timestamp(item.get("scheduled_in"))
    estimated_in = _timestamp(item.get("estimated_in"))
    actual_in = _timestamp(item.get("actual_in"))
    origin_value = item.get("origin")
    destination_value = item.get("destination")
    origin: Mapping[str, Any] = origin_value if isinstance(origin_value, Mapping) else {}
    destination: Mapping[str, Any] = (
        destination_value if isinstance(destination_value, Mapping) else {}
    )
    departure_delay = _delay_minutes(item.get("departure_delay"))
    arrival_delay = _delay_minutes(item.get("arrival_delay"))
    return FlightObservation(
        flight_number=str(item.get("ident_iata") or item.get("ident") or ident).upper(),
        provider_flight_id=_text(item.get("fa_flight_id")),
        observed_at=datetime.now(UTC),
        status=str(item.get("status") or "unknown"),
        origin_airport=_airport_code(origin),
        destination_airport=_airport_code(destination),
        departure_at=actual_out or estimated_out or scheduled_out,
        arrival_at=actual_in or estimated_in or scheduled_in,
        scheduled_departure_at=scheduled_out,
        estimated_departure_at=estimated_out,
        actual_departure_at=actual_out,
        scheduled_arrival_at=scheduled_in,
        estimated_arrival_at=estimated_in,
        actual_arrival_at=actual_in,
        delay_minutes=max(
            (value for value in (departure_delay, arrival_delay) if value is not None),
            default=None,
        ),
        departure_terminal=_text(item.get("terminal_origin")),
        departure_gate=_text(item.get("gate_origin")),
        arrival_terminal=_text(item.get("terminal_destination")),
        arrival_gate=_text(item.get("gate_destination")),
        cancelled=bool(item.get("cancelled")),
        diverted=bool(item.get("diverted")),
        source="flightaware",
        provider="flightaware",
        fetched_at=datetime.now(UTC),
        metadata={
            "aircraft_type": _text(item.get("aircraft_type")),
            "baggage_claim": _text(item.get("baggage_claim")),
            "progress_percent": item.get("progress_percent"),
        },
    )


def _timestamp(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    return parsed.astimezone(UTC)


def _departure_local_date(item: Mapping[str, Any]) -> date | None:
    instant = _timestamp(item.get("scheduled_out") or item.get("estimated_out"))
    if instant is None:
        return None
    origin = item.get("origin") if isinstance(item.get("origin"), Mapping) else {}
    zone_name = origin.get("timezone") if isinstance(origin, Mapping) else None
    if isinstance(zone_name, str):
        try:
            return instant.astimezone(ZoneInfo(zone_name)).date()
        except ZoneInfoNotFoundError:
            pass
    return instant.date()


def _airport_code(value: Mapping[str, Any]) -> str | None:
    code = value.get("code_iata") or value.get("code")
    return str(code).upper() if code else None


def _delay_minutes(value: Any) -> int | None:
    return round(value / 60) if isinstance(value, (int, float)) else None


def _text(value: Any) -> str | None:
    return str(value) if value not in (None, "") else None


__all__ = ["FlightAwareError", "FlightAwareFlightProvider"]
