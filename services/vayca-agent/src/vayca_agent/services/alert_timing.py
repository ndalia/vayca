"""Bounded quiet-hours and cooldown scheduling for outbound alerts."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

_DELAY_COOLDOWN = timedelta(minutes=5)
_MAX_SCAN_MINUTES = 48 * 60
_TIME_RE = re.compile(r"^(?:[01]\d|2[0-3]):[0-5]\d$")


@dataclass(frozen=True, slots=True)
class QuietHours:
    start: time
    end: time
    timezone: ZoneInfo


def parse_quiet_hours(text: str) -> QuietHours:
    """Parse the stored ``HH:MM–HH:MM IANA`` quiet-hours value."""

    if not isinstance(text, str):
        raise ValueError("quiet_hours preference must be text")
    parts = text.strip().split()
    if len(parts) != 2:
        raise ValueError("quiet_hours must be HH:MM–HH:MM IANA")
    window, timezone_name = parts
    window = window.replace("–", "-")
    if window.count("-") != 1:
        raise ValueError("quiet_hours must be HH:MM–HH:MM IANA")
    start_text, end_text = window.split("-")
    if not _TIME_RE.fullmatch(start_text) or not _TIME_RE.fullmatch(end_text):
        raise ValueError("quiet_hours must use HH:MM times")
    try:
        timezone = ZoneInfo(timezone_name)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise ValueError("quiet_hours must use a valid IANA timezone") from exc
    return QuietHours(
        start=time.fromisoformat(start_text),
        end=time.fromisoformat(end_text),
        timezone=timezone,
    )


def schedule_alert_available_at(
    *,
    event_type: str,
    quiet_hours_text: str | None = None,
    last_delay_alert_available_at: str | datetime | None = None,
    now: datetime | None = None,
) -> datetime:
    """Return the earliest UTC time at which an alert may be delivered."""

    current = _as_utc(now or datetime.now(UTC))
    quiet_hours = parse_quiet_hours(quiet_hours_text) if quiet_hours_text is not None else None
    earliest = current
    if event_type == "delay" and last_delay_alert_available_at is not None:
        last_available_at = _parse_utc_timestamp(last_delay_alert_available_at)
        earliest = max(earliest, last_available_at + _DELAY_COOLDOWN)
    if quiet_hours is None or quiet_hours.start == quiet_hours.end:
        return earliest

    candidate = earliest
    # ponytail: at most 2,880 UTC minute checks; use transitions if scheduling volume grows.
    for _ in range(_MAX_SCAN_MINUTES):
        if not _is_quiet(candidate, quiet_hours):
            return candidate
        candidate = (candidate + timedelta(minutes=1)).replace(second=0, microsecond=0)
    raise RuntimeError("quiet-hours scan exceeded its 48-hour bound")


def _is_quiet(candidate: datetime, quiet_hours: QuietHours) -> bool:
    local = candidate.astimezone(quiet_hours.timezone).replace(tzinfo=None).time()
    if quiet_hours.start < quiet_hours.end:
        return quiet_hours.start <= local < quiet_hours.end
    return local >= quiet_hours.start or local < quiet_hours.end


def _parse_utc_timestamp(value: str | datetime) -> datetime:
    if isinstance(value, datetime):
        return _as_utc(value)
    if not isinstance(value, str) or not value.strip():
        raise ValueError("last_delay_alert_available_at must be an ISO UTC timestamp")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError("last_delay_alert_available_at must be an ISO UTC timestamp") from exc
    return _as_utc(parsed)


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("alert timing timestamps must include a timezone")
    return value.astimezone(UTC)


__all__ = ["QuietHours", "parse_quiet_hours", "schedule_alert_available_at"]
