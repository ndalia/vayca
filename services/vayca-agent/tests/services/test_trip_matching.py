from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace

import pytest

from vayca_agent.domain.enums import TripItemKind
from vayca_agent.services.coordinator import _infer_continuation_flight, _same_flight_item
from vayca_agent.services.reservation_extractor import ReservationExtraction
from vayca_agent.services.trip_intake import connected


def flight(identifier="DL681", day=25, **updates):
    values = dict(
        kind=TripItemKind.FLIGHT,
        external_id=identifier,
        title=identifier,
        starts_at=datetime(2026, 9, day, 6, 30, tzinfo=UTC),
        ends_at=datetime(2026, 9, day, 11, 5, tzinfo=UTC),
        metadata_json={"departure_airport": "SFO", "arrival_airport": "ATL"},
    )
    return SimpleNamespace(**(values | updates))


def connection(**updates):
    return ReservationExtraction(
        **(
            dict(
                kind=TripItemKind.FLIGHT,
                external_id="DL1571",
                departure_airport="ATL",
                arrival_airport="STL",
                departure_time_local="8:20 AM",
                arrival_time_local="9:00 AM",
            )
            | updates
        )
    )


def test_two_possible_connection_dates_are_not_resolved_by_latest_arrival():
    extraction = connection()
    for items in ([flight(day=25), flight(day=26)], [flight(day=26), flight(day=25)]):
        inferred, reason = _infer_continuation_flight(extraction, items)
        assert inferred == extraction
        assert reason is None


def test_overnight_connection_uses_local_departure_day():
    previous = flight(ends_at=datetime(2026, 9, 26, 3, 30, tzinfo=UTC))
    inferred, reason = _infer_continuation_flight(connection(), [previous])
    assert inferred.departure_date == date(2026, 9, 26)
    assert inferred.starts_at == datetime(2026, 9, 26, 12, 20, tzinfo=UTC)
    assert inferred.ends_at == datetime(2026, 9, 26, 14, tzinfo=UTC)
    assert reason == "after DL681"


@pytest.mark.parametrize(
    ("airport", "arrival", "end"),
    [
        ("LAX", "6:00 PM", datetime(2026, 9, 25, 1, tzinfo=UTC)),
        ("SYD", "10:00 AM", datetime(2026, 9, 25, 0, tzinfo=UTC)),
    ],
)
def test_date_line_arrival_is_chosen_by_elapsed_time(airport, arrival, end):
    previous = flight(
        ends_at=datetime(2026, 9, 24, 12, tzinfo=UTC),
        metadata_json={"departure_airport": "KIX", "arrival_airport": "HND"},
    )
    extraction = connection(
        departure_airport="HND",
        arrival_airport=airport,
        departure_time_local="12:30 AM",
        arrival_time_local=arrival,
    )
    inferred, reason = _infer_continuation_flight(extraction, [previous])
    assert inferred.departure_date == date(2026, 9, 25)
    assert inferred.starts_at == datetime(2026, 9, 24, 15, 30, tzinfo=UTC)
    assert inferred.ends_at == end
    assert reason is not None


def test_missing_departure_clock_cannot_prove_connection():
    extraction = connection(departure_time_local=None)
    assert _infer_continuation_flight(extraction, [flight()]) == (extraction, None)


def test_explicit_arrival_is_preserved_and_rejects_later_departure():
    arrival = datetime(2026, 9, 25, 14, tzinfo=UTC)
    extraction = connection(ends_at=arrival)
    inferred, reason = _infer_continuation_flight(extraction, [flight(day=25), flight(day=26)])
    assert inferred.starts_at == datetime(2026, 9, 25, 12, 20, tzinfo=UTC)
    assert inferred.ends_at == arrival
    assert reason == "after DL681"


def test_dated_arrival_does_not_attach_to_unrelated_older_flight():
    extraction = connection(ends_at=datetime(2026, 10, 25, 14, tzinfo=UTC))
    assert _infer_continuation_flight(extraction, [flight()]) == (extraction, None)


def test_dst_overlap_cannot_supply_connection_date():
    previous = flight(ends_at=datetime(2026, 11, 1, 4, 30, tzinfo=UTC))
    extraction = connection(departure_time_local="1:30 AM")
    assert _infer_continuation_flight(extraction, [previous]) == (extraction, None)


@pytest.mark.parametrize("gap", [timedelta(0), timedelta(hours=25)])
def test_connection_requires_positive_bounded_gap(gap):
    previous = flight()
    extraction = connection(starts_at=previous.ends_at + gap)
    assert not connected(extraction, previous)


def test_missing_airports_and_nonflights_do_not_connect():
    extraction = connection(departure_airport=None, starts_at=datetime(2026, 9, 25, 12, tzinfo=UTC))
    assert not connected(extraction, flight(metadata_json={}))
    extraction = connection(starts_at=datetime(2026, 9, 25, 12, tzinfo=UTC))
    assert not connected(extraction, flight(kind=TripItemKind.HOTEL))


@pytest.mark.parametrize(
    "changes",
    [
        {},
        {"departure_date": date(2026, 9, 25)},
        {"departure_date": date(2026, 9, 24), "arrival_airport": "SEA"},
    ],
)
def test_flight_number_alone_or_conflicting_occurrence_is_not_duplicate(changes):
    extraction = ReservationExtraction(kind=TripItemKind.FLIGHT, external_id="DL681", **changes)
    assert not _same_flight_item(flight(), extraction)


def test_duplicate_uses_segment_date_not_overall_journey_header():
    extraction = ReservationExtraction(
        kind=TripItemKind.FLIGHT, external_id="DL681", departure_date=date(2026, 9, 24)
    )
    assert _same_flight_item(flight(), extraction)  # 06:30 UTC is still Sep 24 at SFO.
    candidate = flight(starts_at=None, metadata_json={"departure_date": "2026-09-24"})
    assert _same_flight_item(candidate, extraction)
    candidate.metadata_json["departure_date"] = "not a date"
    assert not _same_flight_item(candidate, extraction)


def test_inferred_date_does_not_create_second_identical_flight_occurrence():
    candidate = flight(
        identifier="DL1492",
        starts_at=datetime(2026, 9, 25, 23, 55, tzinfo=UTC),
        ends_at=datetime(2026, 9, 26, 5, 59, tzinfo=UTC),
        metadata_json={
            "departure_airport": "STL",
            "arrival_airport": "SLC",
            "departure_date": "2026-09-25",
            "departure_time_local": "6:55 PM",
            "arrival_time_local": "11:59 PM",
            "date_inferred": True,
        },
    )
    extraction = ReservationExtraction(
        kind=TripItemKind.FLIGHT,
        external_id="DL1492",
        departure_airport="STL",
        arrival_airport="SLC",
        departure_date=date(2026, 9, 28),
        departure_time_local="6:55 PM",
        arrival_time_local="9:10 PM",
    )
    assert _same_flight_item(candidate, extraction)


def test_two_explicit_identical_flight_occurrences_remain_distinct():
    candidate = flight(
        identifier="DL1492",
        metadata_json={
            "departure_airport": "STL",
            "arrival_airport": "SLC",
            "departure_date": "2026-09-25",
            "departure_time_local": "6:55 PM",
            "arrival_time_local": "11:59 PM",
        },
    )
    extraction = ReservationExtraction(
        kind=TripItemKind.FLIGHT,
        external_id="DL1492",
        departure_airport="STL",
        arrival_airport="SLC",
        departure_date=date(2026, 9, 28),
        departure_time_local="6:55 PM",
        arrival_time_local="11:59 PM",
    )
    assert not _same_flight_item(candidate, extraction)
