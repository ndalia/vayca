"""AeroDataBox flight-status adapter (RapidAPI gateway)."""

from __future__ import annotations

import asyncio
import re
import time
from collections.abc import Mapping
from datetime import UTC, date, datetime
from typing import Any
from urllib.parse import quote

import httpx
from pydantic import SecretStr, ValidationError

from vayca_agent.domain.providers import FlightObservation
from vayca_agent.logging import get_logger, log_request

from .errors import ProviderError

AERODATABOX_BASE_URL = "https://aerodatabox.p.rapidapi.com"
AERODATABOX_HOST = "aerodatabox.p.rapidapi.com"
_FLIGHT_IDENTIFIER = re.compile(r"^([A-Za-z]{2,3})\s*[- ]?\s*(\d{1,4})$")
_logger = get_logger("vayca.providers.aerodatabox")


class AeroDataBoxProvider:
    """Look up a dated flight and normalize AeroDataBox's movement contract."""

    name = "aerodatabox"

    def __init__(
        self,
        api_key: str | SecretStr,
        *,
        api_host: str = AERODATABOX_HOST,
        client: httpx.AsyncClient | None = None,
        base_url: str = AERODATABOX_BASE_URL,
        timeout: float = 15.0,
    ) -> None:
        key = api_key.get_secret_value() if isinstance(api_key, SecretStr) else api_key
        if not key.strip():
            raise ValueError("AeroDataBox API key is required")
        if not api_host.strip():
            raise ValueError("AeroDataBox API host is required")
        self._api_key = key
        self._api_host = api_host.strip()
        self._client = client or httpx.AsyncClient(timeout=timeout)
        self._owns_client = client is None
        self._base_url = base_url.rstrip("/")

    async def observe(
        self,
        flight_number: str,
        *,
        departure_date: date | str | None = None,
    ) -> FlightObservation | None:
        if isinstance(departure_date, str):
            departure_date = date.fromisoformat(departure_date.strip())
        identifier = _parse_identifier(flight_number)
        path = f"/flights/Number/{quote(identifier, safe='')}"
        if departure_date is not None:
            path += f"/{departure_date.isoformat()}"
        payload = await self._request(
            path,
            params={"dateLocalRole": "Departure"} if departure_date is not None else {},
        )
        candidates = [item for item in payload if isinstance(item, Mapping)]
        if not candidates:
            return None
        selected = _select_candidate(candidates, identifier)
        try:
            return _observation(identifier, selected, provider=self.name)
        except ValidationError as exc:
            raise ProviderError(
                "MALFORMED_PROVIDER_RESPONSE",
                "The flight provider returned invalid flight data.",
            ) from exc

    async def get_flight_status(
        self,
        airline_code: str,
        flight_number: str,
        departure_date: date | str | None = None,
    ) -> FlightObservation | None:
        """Compatibility alias for callers that use the service method name."""

        if isinstance(departure_date, str):
            departure_date = date.fromisoformat(departure_date.strip())
        return await self.observe(f"{airline_code}{flight_number}", departure_date=departure_date)

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    async def _request(self, path: str, *, params: Mapping[str, str]) -> list[Mapping[str, Any]]:
        started = time.perf_counter()
        headers = {
            "X-RapidAPI-Key": self._api_key,
            "X-RapidAPI-Host": self._api_host,
            "Accept": "application/json",
        }
        for attempt in range(2):
            try:
                response = await self._client.get(
                    f"{self._base_url}{path}", headers=headers, params=params
                )
            except httpx.TimeoutException as exc:
                if attempt == 0:
                    await asyncio.sleep(0.1)
                    continue
                _provider_log(False, None, started)
                raise ProviderError(
                    "PROVIDER_TIMEOUT",
                    "Live flight information is temporarily unavailable.",
                    retryable=True,
                ) from exc
            except httpx.HTTPError as exc:
                if attempt == 0:
                    await asyncio.sleep(0.1)
                    continue
                _provider_log(False, None, started)
                raise ProviderError(
                    "PROVIDER_TEMPORARILY_UNAVAILABLE",
                    "Live flight information is temporarily unavailable.",
                    retryable=True,
                ) from exc

            status_code = response.status_code
            if status_code in {401, 403}:
                _provider_log(False, status_code, started)
                raise ProviderError(
                    "INVALID_CREDENTIALS",
                    "Flight provider credentials were rejected.",
                    status_code=status_code,
                )
            if status_code == 429:
                _provider_log(False, status_code, started)
                raise ProviderError(
                    "QUOTA_EXCEEDED",
                    "Flight provider quota has been exceeded.",
                    retryable=True,
                    status_code=status_code,
                )
            if status_code in {204, 404}:
                _provider_log(True, status_code, started)
                return []
            if status_code >= 500:
                if attempt == 0:
                    await asyncio.sleep(0.1)
                    continue
                _provider_log(False, status_code, started)
                raise ProviderError(
                    "PROVIDER_TEMPORARILY_UNAVAILABLE",
                    "Live flight information is temporarily unavailable.",
                    retryable=True,
                    status_code=status_code,
                )
            if not response.is_success:
                _provider_log(False, status_code, started)
                raise ProviderError(
                    "PROVIDER_ERROR",
                    "The flight provider rejected the request.",
                    status_code=status_code,
                )
            try:
                payload = response.json()
            except ValueError as exc:
                _provider_log(False, status_code, started)
                raise ProviderError(
                    "MALFORMED_PROVIDER_RESPONSE",
                    "The flight provider returned an invalid response.",
                    status_code=status_code,
                ) from exc
            if not isinstance(payload, list) or any(
                not isinstance(item, Mapping) for item in payload
            ):
                _provider_log(False, status_code, started)
                raise ProviderError(
                    "MALFORMED_PROVIDER_RESPONSE",
                    "The flight provider returned an invalid response.",
                    status_code=status_code,
                )
            _provider_log(True, status_code, started)
            return list(payload)
        raise AssertionError("flight provider retry loop did not return")


def _parse_identifier(value: str) -> str:
    match = _FLIGHT_IDENTIFIER.fullmatch(value.strip())
    if match is None:
        raise ValueError("flight number must look like an airline code followed by digits")
    return f"{match.group(1).upper()}{match.group(2)}"


def _select_candidate(candidates: list[Mapping[str, Any]], identifier: str) -> Mapping[str, Any]:
    requested_code = re.match(r"[A-Z]{2,3}", identifier)
    code = requested_code.group(0) if requested_code else ""
    exact = [item for item in candidates if _compact(item.get("number")) == identifier]
    if len(exact) == 1:
        return exact[0]
    if len(exact) > 1:
        candidates = exact
    airline_matches = [
        item
        for item in candidates
        if _airline_code(item.get("airline")) in {code, _icao_to_iata(code)}
    ]
    if len(airline_matches) == 1:
        return airline_matches[0]
    if len(candidates) == 1:
        return candidates[0]
    summarized = [_candidate_summary(item) for item in candidates[:10]]
    raise ProviderError(
        "MULTIPLE_MATCHES",
        "More than one flight matched that identifier and date.",
        details={"candidates": summarized},
    )


def _observation(identifier: str, item: Mapping[str, Any], *, provider: str) -> FlightObservation:
    if not any(item.get(key) for key in ("number", "status", "departure", "arrival")):
        raise ProviderError(
            "MALFORMED_PROVIDER_RESPONSE",
            "The flight provider returned incomplete flight data.",
        )
    departure = _mapping(item.get("departure"))
    arrival = _mapping(item.get("arrival"))
    departure_airport = _airport(departure.get("airport"))
    arrival_airport = _airport(arrival.get("airport"))
    status_raw = _text(item.get("status")) or "Unknown"
    status = _status(status_raw)
    scheduled_departure = _movement_time(departure, "scheduledTime")
    revised_departure = _movement_time(departure, "revisedTime")
    runway_departure = _movement_time(departure, "runwayTime")
    scheduled_arrival = _movement_time(arrival, "scheduledTime")
    revised_arrival = _movement_time(arrival, "revisedTime")
    runway_arrival = _movement_time(arrival, "runwayTime")
    actual_departure = runway_departure if status in {"departed", "airborne", "landed"} else None
    actual_arrival = runway_arrival if status == "landed" else None
    estimated_departure = revised_departure if actual_departure is None else None
    estimated_arrival = revised_arrival if actual_arrival is None else None
    delays = [
        value
        for value in (
            _delay_minutes(scheduled_departure, actual_departure or estimated_departure),
            _delay_minutes(scheduled_arrival, actual_arrival or estimated_arrival),
        )
        if value is not None
    ]
    delay = max(delays) if delays else None
    airline = _mapping(item.get("airline"))
    aircraft = _mapping(item.get("aircraft"))
    last_updated = _timestamp(item.get("lastUpdatedUtc"))
    marketing_airline_code = _airline_code(airline)
    operating_airline = _mapping(item.get("operatingAirline") or item.get("operator"))
    operating_airline_code = _airline_code(operating_airline)
    codeshare_status = _text(item.get("codeshareStatus"))
    if operating_airline_code is None and codeshare_status != "IsCodeshared":
        operating_airline_code = marketing_airline_code
    operating_flight_number = _text(
        item.get("operatingFlightNumber") or item.get("operatingNumber")
    )
    if operating_flight_number is None and operating_airline_code == marketing_airline_code:
        operating_flight_number = _text(item.get("number"))
    return FlightObservation(
        flight_number=_text(item.get("number")) or identifier,
        provider_flight_id=_text(item.get("callSign")),
        observed_at=last_updated or datetime.now(UTC),
        status=status,
        origin_airport=departure_airport.get("iata"),
        destination_airport=arrival_airport.get("iata"),
        departure_at=actual_departure or estimated_departure or scheduled_departure,
        arrival_at=actual_arrival or estimated_arrival or scheduled_arrival,
        scheduled_departure_at=scheduled_departure,
        estimated_departure_at=estimated_departure,
        actual_departure_at=actual_departure,
        scheduled_arrival_at=scheduled_arrival,
        estimated_arrival_at=estimated_arrival,
        actual_arrival_at=actual_arrival,
        delay_minutes=delay,
        departure_terminal=_text(departure.get("terminal")),
        departure_gate=_text(departure.get("gate")),
        arrival_terminal=_text(arrival.get("terminal")),
        arrival_gate=_text(arrival.get("gate")),
        marketing_airline_code=marketing_airline_code,
        operating_airline_code=operating_airline_code,
        operating_flight_number=operating_flight_number,
        origin_airport_icao=departure_airport.get("icao"),
        destination_airport_icao=arrival_airport.get("icao"),
        origin_airport_name=departure_airport.get("name"),
        destination_airport_name=arrival_airport.get("name"),
        origin_airport_city=departure_airport.get("city"),
        destination_airport_city=arrival_airport.get("city"),
        departure_check_in_desk=_text(departure.get("checkInDesk")),
        arrival_baggage_belt=_text(arrival.get("baggageBelt")),
        aircraft_model=_text(aircraft.get("model")),
        aircraft_registration=_text(aircraft.get("reg")),
        cancelled=status == "cancelled",
        diverted=status == "diverted",
        source=provider,
        provider=provider,
        last_updated=last_updated,
        fetched_at=datetime.now(UTC),
        metadata={
            "codeshare_status": codeshare_status,
            "airline_name": _text(airline.get("name")),
            "operating_airline_name": _text(operating_airline.get("name")),
            "departure_quality": departure.get("quality", []),
            "arrival_quality": arrival.get("quality", []),
        },
    )


def _airport(value: Any) -> dict[str, str | None]:
    item = value if isinstance(value, Mapping) else {}
    return {
        "iata": _upper_text(item.get("iata")),
        "icao": _upper_text(item.get("icao")),
        "name": _text(item.get("name")),
        "city": _text(item.get("municipalityName")),
    }


def _movement_time(value: Mapping[str, Any], key: str) -> datetime | None:
    return _timestamp(value.get(key))


def _timestamp(value: Any) -> datetime | None:
    item = value if isinstance(value, Mapping) else {}
    raw = item.get("utc") or item.get("local") if item else value
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    return parsed.astimezone(UTC)


def _delay_minutes(scheduled: datetime | None, actual: datetime | None) -> int | None:
    if scheduled is None or actual is None:
        return None
    return max(0, round((actual - scheduled).total_seconds() / 60))


def _status(value: str) -> str:
    lowered = re.sub(r"[\s_-]+", "", value.casefold())
    if "cancel" in lowered:
        return "cancelled"
    if "divert" in lowered:
        return "diverted"
    if "board" in lowered:
        return "boarding"
    if "checkin" in lowered:
        return "scheduled"
    if "gateclosed" in lowered:
        return "scheduled"
    if "delay" in lowered:
        return "delayed"
    if "enroute" in lowered or "approach" in lowered:
        return "airborne"
    if "depart" in lowered:
        return "departed"
    if "arriv" in lowered or "land" in lowered:
        return "landed"
    if "expect" in lowered:
        return "scheduled"
    return "unknown"


def _candidate_summary(item: Mapping[str, Any]) -> dict[str, object]:
    departure = _mapping(item.get("departure"))
    airport = _mapping(departure.get("airport"))
    scheduled_departure = _timestamp(departure.get("scheduledTime"))
    return {
        "flight_number": _text(item.get("number")),
        "origin_airport": _upper_text(airport.get("iata")),
        "scheduled_departure": scheduled_departure.isoformat()
        if scheduled_departure is not None
        else None,
    }


def _airline_code(value: Any) -> str | None:
    item = _mapping(value)
    return _upper_text(item.get("iata") or item.get("icao"))


def _icao_to_iata(value: str) -> str:
    # AeroDataBox normally returns the IATA code in ``airline``; this keeps
    # candidate selection conservative when a fixture only provides ICAO.
    return {"DAL": "DL", "UAL": "UA", "AAL": "AA", "ASA": "AS"}.get(value, value)


def _compact(value: Any) -> str:
    return "".join(str(value or "").upper().split())


def _upper_text(value: Any) -> str | None:
    value = _text(value)
    return value.upper() if value else None


def _text(value: Any) -> str | None:
    return str(value).strip() if value not in (None, "") else None


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _provider_log(success: bool, status_code: int | None, started: float) -> None:
    log_request(
        _logger,
        "provider_request",
        provider="aerodatabox",
        operation="get_flight_status",
        success=success,
        status_code=status_code or "network",
        latency_ms=round((time.perf_counter() - started) * 1000),
    )


AeroDataBoxFlightProvider = AeroDataBoxProvider
AeroDataBoxError = ProviderError

__all__ = [
    "AERODATABOX_BASE_URL",
    "AERODATABOX_HOST",
    "AeroDataBoxError",
    "AeroDataBoxFlightProvider",
    "AeroDataBoxProvider",
]
