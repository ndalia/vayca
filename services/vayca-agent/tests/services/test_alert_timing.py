from datetime import UTC, datetime

import pytest

from vayca_agent.services.alert_timing import schedule_alert_available_at


def test_normal_quiet_window_and_missing_preference() -> None:
    now = datetime(2026, 9, 2, 12, 30, 42, tzinfo=UTC)
    assert schedule_alert_available_at(event_type="cancelled", now=now) == now
    assert schedule_alert_available_at(
        event_type="cancelled", quiet_hours_text="12:00–13:00 UTC", now=now
    ) == datetime(2026, 9, 2, 13, 0, tzinfo=UTC)


def test_overnight_quiet_window() -> None:
    now = datetime(2026, 9, 2, 23, 15, tzinfo=UTC)
    assert schedule_alert_available_at(
        event_type="gate", quiet_hours_text="22:00-07:00 UTC", now=now
    ) == datetime(2026, 9, 3, 7, 0, tzinfo=UTC)


@pytest.mark.parametrize(
    ("now", "quiet_hours", "expected"),
    [
        (
            datetime(2026, 3, 8, 6, 59, tzinfo=UTC),
            "01:00–04:00 America/New_York",
            datetime(2026, 3, 8, 8, 0, tzinfo=UTC),
        ),
        (
            datetime(2026, 11, 1, 5, 59, tzinfo=UTC),
            "01:00–02:00 America/New_York",
            datetime(2026, 11, 1, 7, 0, tzinfo=UTC),
        ),
    ],
)
def test_dst_gap_and_fold_walk_utc_minutes(
    now: datetime, quiet_hours: str, expected: datetime
) -> None:
    assert (
        schedule_alert_available_at(event_type="cancelled", quiet_hours_text=quiet_hours, now=now)
        == expected
    )


def test_delay_cooldown_is_before_quiet_hours_and_other_alerts_ignore_it() -> None:
    now = datetime(2026, 9, 2, 12, 2, tzinfo=UTC)
    last = "2026-09-02T12:00:00Z"
    assert schedule_alert_available_at(
        event_type="delay", last_delay_alert_available_at=last, now=now
    ) == datetime(2026, 9, 2, 12, 5, tzinfo=UTC)
    assert schedule_alert_available_at(
        event_type="delay",
        quiet_hours_text="12:04-13:00 UTC",
        last_delay_alert_available_at=last,
        now=now,
    ) == datetime(2026, 9, 2, 13, 0, tzinfo=UTC)
    assert (
        schedule_alert_available_at(
            event_type="cancelled", last_delay_alert_available_at=last, now=now
        )
        == now
    )


def test_equal_endpoints_disable_quiet_hours() -> None:
    now = datetime(2026, 9, 2, 22, 15, tzinfo=UTC)
    assert (
        schedule_alert_available_at(
            event_type="cancelled", quiet_hours_text="22:00–22:00 UTC", now=now
        )
        == now
    )


@pytest.mark.parametrize("event_type", ["gate", "terminal", "cancelled", "diverted"])
def test_operational_alerts_bypass_delay_cooldown(event_type):
    now = datetime(2026, 9, 2, 12, 2, tzinfo=UTC)
    assert (
        schedule_alert_available_at(
            event_type=event_type, last_delay_alert_available_at=now, now=now
        )
        == now
    )


@pytest.mark.parametrize(
    "quiet_hours",
    ["22:00–07:00", "25:00-07:00 UTC", "22:00-07:00 Mars/Phobos", "22:00-07:00-UTC"],
)
def test_invalid_quiet_hours_raise_value_error(quiet_hours: str) -> None:
    with pytest.raises(ValueError):
        schedule_alert_available_at(event_type="delay", quiet_hours_text=quiet_hours)
