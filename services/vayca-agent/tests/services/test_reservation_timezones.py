from datetime import UTC, date, datetime

import pytest

from vayca_agent.domain.messages import MessageAttachment
from vayca_agent.services.attachment_service import AttachmentService
from vayca_agent.services.reservation_extractor import (
    ReservationExtractor,
    local_airport_datetime_for_clock,
)


@pytest.mark.parametrize(
    ("day", "clock", "airport", "expected"),
    [
        (date(2026, 3, 8), "2:30 AM", "SFO", None),
        (date(2026, 11, 1), "1:30 AM", "SFO", None),
        (date(2026, 11, 1), "1:30 AM", "XXX", None),
        (date(2026, 3, 8), "3:30 AM", "SFO", datetime(2026, 3, 8, 10, 30, tzinfo=UTC)),
        (date(2026, 11, 1), "2:30 AM", "SFO", datetime(2026, 11, 1, 10, 30, tzinfo=UTC)),
        (date(2026, 11, 1), "1:30 AM", "PHX", datetime(2026, 11, 1, 8, 30, tzinfo=UTC)),
    ],
)
def test_airport_clock_requires_one_real_instant(day, clock, airport, expected):
    assert local_airport_datetime_for_clock(day, clock, airport) == expected


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("departure", "arrival", "day", "clock"),
    [
        ("March 8, 2026 at 2:30 AM", "March 8, 2026 at 5:30 AM", date(2026, 3, 8), "2:30 AM"),
        (
            "November 1, 2026 at 1:30 AM",
            "November 1, 2026 at 5:30 AM",
            date(2026, 11, 1),
            "1:30 AM",
        ),
    ],
)
async def test_unresolved_departure_does_not_shift_arrival_into_departure(
    departure, arrival, day, clock
):
    result = await ReservationExtractor(AttachmentService()).extract(
        MessageAttachment(filename="ticket.txt", content_type="text/plain"),
        f"Flight AS1087\nSFO to SEA\n{departure}\n{arrival}",
    )
    assert result.starts_at is None
    assert result.departure_date == day
    assert result.departure_time_local == clock
    assert result.ends_at == datetime(
        day.year, day.month, day.day, 12 if day.month == 3 else 13, 30, tzinfo=UTC
    )
    assert result.arrival_time_local == "5:30 AM"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("offset", "hour"), [("PDT", 8), ("PST", 9), ("-0700", 8), ("-08:00", 9), ("UTC", 1)]
)
async def test_explicit_offset_disambiguates_repeated_clock(offset, hour):
    result = await ReservationExtractor(AttachmentService()).extract(
        MessageAttachment(filename="ticket.txt", content_type="text/plain"),
        f"Flight AS1087\nSFO to SEA\nNovember 1, 2026 at 1:30 AM {offset}",
    )
    assert result.starts_at == datetime(2026, 11, 1, hour, 30, tzinfo=UTC)


@pytest.mark.asyncio
async def test_dated_departure_preserves_undated_arrival_clock():
    result = await ReservationExtractor(AttachmentService()).extract(
        MessageAttachment(filename="ticket.txt", content_type="text/plain"),
        "Flight AS1087\nSFO to SEA\nNovember 1, 2026 at 1:30 AM PST\nArrival 5:30 AM",
    )
    assert result.departure_time_local == "1:30 AM"
    assert result.arrival_time_local == "5:30 AM"
    assert result.starts_at == datetime(2026, 11, 1, 9, 30, tzinfo=UTC)


@pytest.mark.asyncio
@pytest.mark.parametrize("model_day", [1, 2])
@pytest.mark.parametrize("clock", ["1:30 AM", "01:30"])
async def test_model_cannot_guess_offset_or_change_date_for_ambiguous_visible_departure(
    model_day, clock
):
    class Model:
        async def extract_reservation(self, evidence):
            return {"kind": "flight", "starts_at": datetime(2026, 11, model_day, 8, 30, tzinfo=UTC)}

    result = await ReservationExtractor(
        AttachmentService(), Model(), local_confidence_threshold=1
    ).extract(
        MessageAttachment(filename="ticket.txt", content_type="text/plain"),
        f"Flight AS1087\nSFO to SEA\nNovember 1, 2026 at {clock}",
    )
    assert result.starts_at is None
    assert result.departure_date == date(2026, 11, 1)
    assert result.departure_time_local == clock
    assert result.extraction_method == "model"
