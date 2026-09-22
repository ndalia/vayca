"""Small, deterministic parser for conversational trip creation."""

from __future__ import annotations

import re
from calendar import month_name
from dataclasses import dataclass
from datetime import date, timedelta

from vayca_agent.recommendation.geography import destination_name
from vayca_agent.recommendation.intent import is_trip_planning_request

from .trip_intake import destination_timezone

_MONTHS = {
    name: index
    for index, names in enumerate(
        (
            ("january", "jan"),
            ("february", "feb"),
            ("march", "mar"),
            ("april", "apr"),
            ("may",),
            ("june", "jun"),
            ("july", "jul"),
            ("august", "aug"),
            ("september", "sep", "sept"),
            ("october", "oct"),
            ("november", "nov"),
            ("december", "dec"),
        ),
        1,
    )
    for name in names
}
_MONTH_PATTERN = "|".join(sorted(_MONTHS, key=len, reverse=True))
_DURATION_NUMBERS = {
    "zero": 0,
    "a": 1,
    "an": 1,
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "ten": 10,
    "eleven": 11,
    "twelve": 12,
    "thirteen": 13,
    "fourteen": 14,
    "fifteen": 15,
    "sixteen": 16,
    "seventeen": 17,
    "eighteen": 18,
    "nineteen": 19,
    "twenty": 20,
    "thirty": 30,
}
_DURATION_BASE_WORDS = "|".join(sorted(_DURATION_NUMBERS, key=len, reverse=True))
_DURATION_WORD = (
    rf"(?:\d+|(?:twenty|thirty)[- ]+(?:one|two|three|four|five|six|seven|eight|nine)|"
    rf"{_DURATION_BASE_WORDS})"
)
_DURATION_RE = re.compile(rf"\b(?P<count>{_DURATION_WORD})[- ]+(?P<unit>days?|weeks?)\b", re.I)
_DURATION_PHRASE = rf"{_DURATION_WORD}[- ]+(?:days?|weeks?)"


@dataclass(frozen=True, slots=True)
class TripCreation:
    destination: str
    starts_on: date | None
    ends_on: date | None
    timezone: str
    month: int | None = None
    year: int | None = None
    duration_days: int | None = None

    @property
    def needs_dates(self) -> bool:
        return self.starts_on is None or self.ends_on is None

    @property
    def duration_conflicts_with_dates(self) -> bool:
        return (
            self.duration_days is not None
            and self.starts_on is not None
            and self.ends_on is not None
            and (self.ends_on - self.starts_on).days + 1 != self.duration_days
        )


def is_trip_creation_request(text: str) -> bool:
    """Recognize creation, not a question about an existing trip."""

    if is_trip_planning_request(text):
        return False
    return bool(
        re.search(
            r"\b(?:create|make|start|set\s+up|organize|plan|book)\s+"
            r"(?:(?:a|an|my|our|the)\s+)?(?:(?:new|another|separate)\s+)?"
            rf"(?:{_DURATION_PHRASE}\s+)?"
            r"(?:trip|plan|itinerary)\b"
            r"|\b(?:create|make|start|set\s+up|organize|plan|book)\s+"
            r"(?:(?:a|an|my|our|the)\s+)?(?:(?:new|another|separate)\s+)?"
            rf"(?:{_DURATION_PHRASE}\s+)?"
            rf"(?!(?:{_DURATION_PHRASE})\s+)"
            r"[A-Za-z][A-Za-z'’-]*(?:\s+[A-Za-z][A-Za-z'’-]*){0,5}\s+trip\b"
            r"|\bplanning\s+(?:for\s+)?(?:a\s+|an\s+|my\s+|our\s+|new\s+)?trip\b"
            r"|\b(?:new|another|separate)\s+(?:trip|plan|itinerary)\s+"
            r"(?:to|in|for)\s+[A-Za-z]",
            text,
            re.I,
        )
    )


def _year_for_month(month: int, reference_date: date) -> int:
    return reference_date.year + (month < reference_date.month)


def _month_number(value: str) -> int:
    return _MONTHS[value.casefold().rstrip(".")]


def _destination(text: str) -> str | None:
    match = re.search(r"\btrip\s+(?:to|in|for)\s+(.+)", text, re.I)
    if not match:
        match = re.search(
            r"\b(?:create|make|start|set\s+up|organize|plan|book)\s+"
            r"(?:(?:a|an|my|our|the)\s+)?(?:(?:new|another|separate)\s+)?"
            rf"(?:{_DURATION_PHRASE}\s+)?"
            rf"(?!(?:{_DURATION_PHRASE})\s+)"
            rf"(?!(?:(?:a|an|my|our|the|new|another|separate)\s+)?"
            rf"{_DURATION_PHRASE}\s+)"
            r"(?!(?:a|an|my|our|the|new|another|separate)\s+trip\b)(.+?)\s+trip\b",
            text,
            re.I,
        )
    if not match:
        match = re.search(
            r"\b(?:create|make|start|set\s+up|organize|plan|book)\s+"
            r"(?:(?:a|an|my|our|the|new|another|separate)\s+)*"
            rf"(?:{_DURATION_PHRASE}\s+)?"
            r"(?:plan|itinerary)\s+(?:to|in|for)\s+(.+)",
            text,
            re.I,
        )
    if not match:
        match = re.search(
            r"\b(?:new|another|separate)\s+(?:trip|plan|itinerary)\s+"
            r"(?:to|in|for)\s+(.+)",
            text,
            re.I,
        )
    if not match:
        return None
    value = destination_name(match.group(1))
    value = re.split(
        rf"\s+for\s+(?:about\s+|around\s+)?{_DURATION_PHRASE}\b|"
        rf"\s+(?:(?:anytime|any\s+time)\s+)?(?:in|from|between|on|starting|during)\s+|"
        rf"\s+(?:{_MONTH_PATTERN})\b|"
        r"\s+\d{1,2}(?:st|nd|rd|th)?\b|\s+\d{4}-\d{2}-\d{2}|[.!?]",
        value,
        maxsplit=1,
        flags=re.I,
    )[0]
    value = re.sub(r"\s+", " ", value).strip(" ,")
    return destination_name(value[:100]) or None


def _parse_duration_days(text: str) -> int | None:
    match = _DURATION_RE.search(text)
    if not match:
        return None
    count_text = match.group("count").casefold()
    parts = re.split(r"[- ]+", count_text)
    count = (
        (int(count_text.lstrip("0") or "0") if len(count_text.lstrip("0") or "0") <= 3 else 31)
        if count_text.isdigit()
        else sum(_DURATION_NUMBERS[part] for part in parts)
    )
    days = count * (7 if match.group("unit").casefold().startswith("week") else 1)
    return days


def _pending_destination(text: str, pending: dict[str, object]) -> str | None:
    if pending.get("awaiting") != "destination":
        return None
    value = re.sub(r"[.!?]+$", "", text).strip(" ,")
    if not value or len(value) > 100:
        return None
    if re.search(r"\d|\b(?:dates?|when|month|year|not sure|don't know)\b", value, re.I):
        return None
    natural_destination = re.search(r"\b(?:go|travel|fly|head|visit)\s+to\s+(.+)", value, re.I)
    if natural_destination:
        value = natural_destination.group(1).strip(" ,")
    value = re.sub(r"\s+as\s+(?:the\s+)?destination\b.*$", "", value, flags=re.I)
    return destination_name(re.sub(r"\s+", " ", value))


def _parse_iso_dates(text: str) -> tuple[date, date] | None:
    values = []
    for value in re.findall(r"\b\d{4}-\d{2}-\d{2}\b", text):
        try:
            values.append(date.fromisoformat(value))
        except ValueError:
            return None
    if not values:
        return None
    return values[0], values[-1]


def _parse_month_dates(
    text: str,
    *,
    reference_date: date,
    pending_month: int | None = None,
    pending_year: int | None = None,
) -> tuple[date, date] | None:
    range_match = re.search(
        rf"\b(?P<month>{_MONTH_PATTERN})\.?\s+(?P<start>\d{{1,2}})(?:st|nd|rd|th)?\s*"
        rf"(?:[-–—]|\bto\b|\bthrough\b)\s*"
        rf"(?:(?P<end_month>{_MONTH_PATTERN})\.?\s+)?"
        rf"(?P<end>\d{{1,2}})(?:st|nd|rd|th)?(?:\s*,?\s*(?P<year>\d{{4}}))?\b",
        text,
        re.I,
    )
    if range_match:
        month = _month_number(range_match.group("month"))
        year = int(
            range_match.group("year") or pending_year or _year_for_month(month, reference_date)
        )
        end_month = (
            _month_number(range_match.group("end_month"))
            if range_match.group("end_month")
            else month
        )
        try:
            return date(year, month, int(range_match.group("start"))), date(
                year if end_month >= month else year + 1,
                end_month,
                int(range_match.group("end")),
            )
        except ValueError:
            return None

    pending_range = re.fullmatch(
        r"\s*(\d{1,2})(?:st|nd|rd|th)?\s*(?:[-–—]|to|through)\s*"
        r"(\d{1,2})(?:st|nd|rd|th)?(?:\s*,?\s*(\d{4}))?\s*",
        text,
        re.I,
    )
    if pending_range and pending_month:
        year = int(
            pending_range.group(3) or pending_year or _year_for_month(pending_month, reference_date)
        )
        try:
            return date(year, pending_month, int(pending_range.group(1))), date(
                year, pending_month, int(pending_range.group(2))
            )
        except ValueError:
            return None

    single = re.search(
        rf"\b(?P<month>{_MONTH_PATTERN})\.?\s+(?P<day>\d{{1,2}})(?:st|nd|rd|th)?"
        rf"(?:\s*,?\s*(?P<year>\d{{4}}))?\b",
        text,
        re.I,
    )
    if single:
        month = _month_number(single.group("month"))
        year = int(single.group("year") or pending_year or _year_for_month(month, reference_date))
        try:
            value = date(year, month, int(single.group("day")))
        except ValueError:
            return None
        return value, value
    return None


def parse_trip_request(
    text: str,
    *,
    reference_date: date,
    pending: dict[str, object] | None = None,
) -> TripCreation | None:
    """Parse a trip request; missing dates remain explicit instead of guessed."""

    pending = pending or {}
    destination = str(
        pending.get("destination")
        or _destination(text)
        or _pending_destination(text, pending)
        or ""
    ).strip()
    duration_answer = (
        pending.get("awaiting") == "duration" and _parse_duration_days(text) is not None
    )
    if not destination and not is_trip_creation_request(text) and not duration_answer:
        return None
    pending_month = int(pending["month"]) if pending.get("month") else None
    pending_year = int(pending["year"]) if pending.get("year") else None
    duration_days = int(pending["duration_days"]) if pending.get("duration_days") else None
    parsed_duration = _parse_duration_days(text)
    if parsed_duration is not None:
        duration_days = parsed_duration
    pending_dates = None
    if pending.get("starts_on") and pending.get("ends_on"):
        try:
            pending_dates = (
                date.fromisoformat(str(pending["starts_on"])),
                date.fromisoformat(str(pending["ends_on"])),
            )
        except (TypeError, ValueError):
            pending_dates = None
    dates = (
        _parse_iso_dates(text)
        or _parse_month_dates(
            text,
            reference_date=reference_date,
            pending_month=pending_month,
            pending_year=pending_year,
        )
        or pending_dates
    )
    if dates and duration_days and 1 <= duration_days <= 30 and dates[0] == dates[1]:
        dates = dates[0], dates[0] + timedelta(days=duration_days - 1)
    month_match = re.search(rf"\b({_MONTH_PATTERN})\.?\s*(\d{{4}})?\b", text, re.I)
    month = pending_month or (_month_number(month_match.group(1)) if month_match else None)
    year = pending_year or (
        int(month_match.group(2))
        if month_match and month_match.group(2)
        else _year_for_month(month, reference_date)
        if month
        else None
    )
    return TripCreation(
        destination=destination,
        starts_on=dates[0] if dates else None,
        ends_on=dates[1] if dates else None,
        timezone=destination_timezone(destination),
        month=month,
        year=year,
        duration_days=duration_days,
    )


def trip_creation_question(request: TripCreation) -> str:
    if request.duration_days is not None and not 1 <= request.duration_days <= 30:
        return "I can plan 1–30 days at a time. Tell me a shorter stay or a specific stretch."
    if request.duration_conflicts_with_dates:
        days = (request.ends_on - request.starts_on).days + 1
        return (
            f"I have {request.duration_days} days, but those dates cover {days} days. "
            "Tell me which dates or duration to use."
        )
    if not request.destination:
        if request.month and request.year:
            return (
                "I can help plan the whole trip with you. What city or region should it be in? "
                f"I’ll keep {month_name[request.month]} {request.year} in mind."
            )
        return (
            "I can help plan the whole trip with you. Where are you going? "
            "Reply with a city or region "
            "and I’ll ask for the dates next."
        )
    if request.month and request.year:
        return (
            f"{request.destination} sounds good. I'll help turn it into a day-by-day plan. "
            "What start and end dates should I use in "
            f"{month_name[request.month]} {request.year}? "
            "You can also tell me the number of days. For example, Oct 10–15."
        )
    if request.duration_days and request.needs_dates:
        return (
            f"I have {request.destination} as the destination. I'll plan "
            f"{request.duration_days} days. What start date should I use? "
            "For example, October 10, 2026."
        )
    return (
        f"I have {request.destination} as the destination. Let's build a day-by-day plan. "
        "What start and end dates should I use, and how many days will you be there? "
        "For example, October 10–15, 2026."
    )


def date_question(request: TripCreation) -> str:
    """Backward-compatible date prompt for callers outside the conversation flow."""

    return trip_creation_question(request)
