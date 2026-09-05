"""AirLabs Flight Information API adapter."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, date, datetime
from typing import Any

import httpx
from pydantic import SecretStr

from vayca_agent.domain.providers import FlightObservation

AIRLABS_BASE_URL = "https://airlabs.co/api/v9"


class AirLabsError(RuntimeError):
    """Raised when AirLabs rejects or returns an unusable lookup."""


class AirLabsFlightProvider:
    name = "airlabs"

    def __init__(
        self,
        api_key: str | SecretStr,
        *,
        client: httpx.AsyncClient | None = None,
        base_url: str = AIRLABS_BASE_URL,
        timeout: float = 15.0,
    ) -> None:
        key = api_key.get_secret_value() if isinstance(api_key, SecretStr) else api_key
        if not key.strip():
            raise ValueError("AirLabs API key is required")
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
        del departure_date  # AirLabs returns the closest matching scheduled/live flight.
        ident = "".join(character for character in flight_number.upper() if character.isalnum())
        if not ident:
            raise ValueError("flight number is required")
        response = await self._client.get(
            f"{self._base_url}/flight",
            params={"flight_iata": ident, "api_key": self._api_key},
        )
        if response.status_code == 404:
            return None
        if not response.is_success:
            raise AirLabsError(f"AirLabs lookup failed with HTTP {response.status_code}")
        payload = response.json()
        if not isinstance(payload, Mapping):
            raise AirLabsError("AirLabs response was not an object")
        if payload.get("error"):
            return None
        return _observation(ident, payload)

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()


def _observation(ident: str, item: Mapping[str, Any]) -> FlightObservation:
    scheduled_departure = _timestamp(item.get("dep_time_utc"), item.get("dep_time_ts"))
    estimated_departure = _timestamp(item.get("dep_estimated_utc"), item.get("dep_estimated_ts"))
    scheduled_arrival = _timestamp(item.get("arr_time_utc"), item.get("arr_time_ts"))
    estimated_arrival = _timestamp(item.get("arr_estimated_utc"), item.get("arr_estimated_ts"))
    status = str(item.get("status") or "unknown")
    lowered = status.casefold()
    delay = _delay(item.get("arr_delayed"), item.get("dep_delayed"), item.get("delayed"))
    return FlightObservation(
        flight_number=str(item.get("flight_iata") or ident).upper(),
        provider_flight_id=_text(item.get("flight_icao") or item.get("hex")),
        observed_at=_timestamp(None, item.get("updated")) or datetime.now(UTC),
        status=status,
        origin_airport=_airport(item.get("dep_iata")),
        destination_airport=_airport(item.get("arr_iata")),
        departure_at=estimated_departure or scheduled_departure,
        arrival_at=estimated_arrival or scheduled_arrival,
        scheduled_departure_at=scheduled_departure,
        estimated_departure_at=estimated_departure,
        scheduled_arrival_at=scheduled_arrival,
        estimated_arrival_at=estimated_arrival,
        delay_minutes=delay,
        departure_terminal=_text(item.get("dep_terminal")),
        departure_gate=_text(item.get("dep_gate")),
        arrival_terminal=_text(item.get("arr_terminal")),
        arrival_gate=_text(item.get("arr_gate")),
        cancelled="cancel" in lowered,
        diverted="divert" in lowered,
        source="airlabs",
        provider="airlabs",
        fetched_at=datetime.now(UTC),
        metadata={
            "aircraft": _text(item.get("aircraft_icao")),
            "airline": _text(item.get("airline_iata")),
            "baggage_claim": _text(item.get("arr_baggage")),
            "latitude": item.get("lat"),
            "longitude": item.get("lng"),
        },
    )


def _timestamp(value: Any, unix_value: Any = None) -> datetime | None:
    if isinstance(value, str) and value.strip():
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            try:
                parsed = datetime.strptime(value, "%Y-%m-%d %H:%M").replace(tzinfo=UTC)
            except ValueError:
                parsed = None
        if parsed is not None:
            return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed.astimezone(UTC)
    if isinstance(unix_value, (int, float)):
        try:
            return datetime.fromtimestamp(unix_value, tz=UTC)
        except (OverflowError, OSError, ValueError):
            return None
    return None


def _airport(value: Any) -> str | None:
    text = _text(value)
    return text.upper() if text else None


def _delay(*values: Any) -> int | None:
    numbers = [round(float(value)) for value in values if isinstance(value, (int, float))]
    return max(numbers, default=None)


def _text(value: Any) -> str | None:
    return str(value) if value not in (None, "") else None


__all__ = ["AIRLABS_BASE_URL", "AirLabsError", "AirLabsFlightProvider"]
