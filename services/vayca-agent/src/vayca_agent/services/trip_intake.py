"""Conservative trip matching and explicit conversation choices."""

import re
from datetime import timedelta
from functools import lru_cache

import airportsdata

from vayca_agent.domain.enums import TripItemKind


@lru_cache(maxsize=1)
def _airports():
    return airportsdata.load("IATA")


def _normalize(value):
    return re.sub(r"\bsaint\b", "st", re.sub(r"[^\w]+", " ", value.casefold())).strip()


@lru_cache(maxsize=1)
def _cities():
    aliases = {}
    for code, airport in _airports().items():
        city = _normalize(airport.get("city", ""))
        if len(city) >= 5:
            aliases.setdefault(city, []).append(code)
    return aliases


_COUNTRY_TIMEZONES = {"greece": "Europe/Athens"}


def destination_timezone(destination: str) -> str:
    """Use a known airport timezone for a human destination; UTC is explicit fallback."""

    query = _normalize(destination)
    if query in _COUNTRY_TIMEZONES:
        return _COUNTRY_TIMEZONES[query]
    airports = _airports()
    if query.upper() in airports and airports[query.upper()].get("tz"):
        return airports[query.upper()]["tz"]
    for city, codes in _cities().items():
        if city == query or query.startswith(city + " "):
            timezones = [airports.get(code, {}).get("tz") for code in codes]
            timezones = [timezone for timezone in timezones if timezone]
            if timezones:
                return max(set(timezones), key=timezones.count)
    return "UTC"


def airport_city(airport_code: str | None) -> str | None:
    if not airport_code:
        return None
    airport = _airports().get(airport_code.upper())
    city = airport.get("city") if airport else None
    return city.strip() or None if city else None


def trip_query_clues(text):
    """Resolve place names locally; query matching trip IDs in SQL, not all flight rows."""
    query = _normalize(text)
    ignored = {
        "can",
        "and",
        "for",
        "the",
        "our",
        "are",
        "all",
        "has",
        "had",
        "not",
        "new",
        "now",
        "one",
        "get",
        "use",
        "see",
        "was",
        "her",
        "his",
        "you",
        "how",
        "may",
        "day",
    }
    clues = [
        ("airport", [word.upper()])
        for word in re.findall(r"\b[A-Za-z]{3}\b", text)
        if word.upper() in _airports()
        and (
            word.isupper()
            or (
                word.casefold() not in ignored
                and (
                    query == word.casefold()
                    or re.search(rf"\b(?:from|to|via|for) {word.casefold()}\b", query)
                    or re.search(rf"\b{word.casefold()} (?:itinerary|trip|flight)\b", query)
                )
            )
        )
    ]
    clues.extend(
        ("destination", [city, *codes])
        for city, codes in _cities().items()
        if re.search(rf"\b{re.escape(city)}\b", query)
    )
    clues.extend(
        ("flight", [airline + number])
        for airline, space, number in re.findall(r"\b([A-Z]{2,3})(\s*)(\d{1,4})\b", text.upper())
        if not (space and airline in {"AT", "ON", "IN", "TO", "FOR", "THE", "AND"})
    )
    return clues


def trip_number(text: str) -> int | None:
    match = re.search(r"\btrip\s*#?\s*(\d+)\b", text, re.I)
    if match:
        return int(match.group(1))
    for number, word in enumerate(("first", "second", "third", "fourth", "fifth"), 1):
        if re.search(rf"\b{word}\s+trip\b", text, re.I):
            return number
    return None


def home_airport(text: str) -> str | None:
    codes = _airports()
    explicit = re.search(r"\bhome(?: base| airport)?(?: is)?[ :]+([A-Za-z]{3})[.!]?$", text, re.I)
    words = (
        [explicit.group(1)]
        if explicit
        else [text]
        if re.fullmatch(r"[A-Za-z]{3}", text)
        else re.findall(r"\b[A-Z]{3}\b", text)
    )
    matches = {word.upper() for word in words if word.upper() in codes}
    return next(iter(matches)) if len(matches) == 1 else None


def trip_list(trips) -> str:
    return "\n".join(
        f"{index}. {trip.name} · {trip.starts_on:%b %d}–{trip.ends_on:%b %d, %Y}"
        for index, trip in enumerate(trips, 1)
    )


def connected(extraction, item) -> bool:
    """Only a short, chronologically consistent airport connection is conclusive."""
    if extraction.kind is not TripItemKind.FLIGHT or item.kind is not TripItemKind.FLIGHT:
        return False
    metadata = item.metadata_json or {}
    if extraction.starts_at and item.ends_at:
        if (
            extraction.departure_airport
            and metadata.get("arrival_airport") == extraction.departure_airport
        ):
            gap = extraction.starts_at - item.ends_at
            if timedelta(0) < gap <= timedelta(hours=24):
                return True
    if extraction.ends_at and item.starts_at:
        if extraction.arrival_airport and extraction.arrival_airport == metadata.get(
            "departure_airport"
        ):
            gap = item.starts_at - extraction.ends_at
            if timedelta(0) < gap <= timedelta(hours=24):
                return True
    return False
