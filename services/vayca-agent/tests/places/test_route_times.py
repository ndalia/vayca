from datetime import UTC, date, datetime
from types import SimpleNamespace
from uuid import UUID

import pytest

from vayca_agent.places.engine import _travel
from vayca_agent.places.request import DayRequest
from vayca_agent.recommendation.route import RouteEstimate


class _Result:
    def __init__(self, rows):
        self._rows = rows

    def all(self):
        return self._rows


class _Session:
    async def execute(self, statement, _parameters):
        sql = str(statement)
        if "CROSS JOIN" in sql:
            return _Result(
                [
                    (PLACE_A, PLACE_A, 0),
                    (PLACE_A, PLACE_B, 1_000),
                    (PLACE_B, PLACE_A, 1_000),
                    (PLACE_B, PLACE_B, 0),
                ]
            )
        return _Result(
            [
                (PLACE_A, 37.770, -122.420, 500),
                (PLACE_B, 37.775, -122.420, 700),
            ]
        )


class _VerifiedRoutes:
    name = "fixture_routes"
    verified = True

    def __init__(self):
        self.calls = []

    async def route(self, origin, destination, *, travel_mode):
        self.calls.append((origin, destination, travel_mode))
        return RouteEstimate(
            origin=origin,
            destination=destination,
            travel_mode=travel_mode,
            duration_minutes=7,
            distance_km=1.2,
            source=self.name,
            verified=True,
        )


class _UnverifiedRoutes(_VerifiedRoutes):
    verified = False


PLACE_A = UUID("00000000-0000-0000-0000-000000000001")
PLACE_B = UUID("00000000-0000-0000-0000-000000000002")


def _request(**values):
    return DayRequest(
        day=date(2026, 9, 10),
        start_at=datetime(2026, 9, 10, 9, tzinfo=UTC),
        end_at=datetime(2026, 9, 10, 17, tzinfo=UTC),
        timezone="UTC",
        latitude=37.77,
        longitude=-122.42,
        budget={"currency": "USD", "hard_limit": "50"},
        **values,
    )


@pytest.mark.asyncio
async def test_configured_verified_provider_supplies_route_times():
    provider = _VerifiedRoutes()
    telemetry = {}
    matrix = await _travel(
        SimpleNamespace(session=_Session()),
        UUID("00000000-0000-0000-0000-000000000099"),
        [str(PLACE_A), str(PLACE_B)],
        _request(travel_mode="transit"),
        routing_provider=provider,
        telemetry=telemetry,
    )

    legs = [estimate for (origin, destination), estimate in matrix.items() if origin != destination]
    assert len(provider.calls) == 4
    assert len(legs) == 4
    assert all(estimate.source == "fixture_routes" for estimate in legs)
    assert all(estimate.verified is True for estimate in legs)
    assert all(estimate.duration_minutes == 7 for estimate in legs)
    assert telemetry == {
        "travel_time_provider_calls": 4,
        "travel_time_provider_failures": 0,
        "travel_time_fallback_legs": 0,
        "travel_time_provider_budget_exhausted": False,
    }


@pytest.mark.asyncio
async def test_distance_matrix_is_explicitly_unverified_without_live_provider():
    telemetry = {}
    matrix = await _travel(
        SimpleNamespace(session=_Session()),
        UUID("00000000-0000-0000-0000-000000000099"),
        [str(PLACE_A), str(PLACE_B)],
        _request(travel_mode="driving"),
        telemetry=telemetry,
    )

    legs = [estimate for (origin, destination), estimate in matrix.items() if origin != destination]
    assert all(estimate.source == "postgis_distance" for estimate in legs)
    assert all(estimate.verified is False for estimate in legs)
    assert all(estimate.travel_mode == "driving" for estimate in legs)
    assert telemetry == {
        "travel_time_provider_calls": 0,
        "travel_time_provider_failures": 0,
        "travel_time_fallback_legs": 4,
        "travel_time_provider_budget_exhausted": False,
    }


@pytest.mark.asyncio
async def test_unverified_provider_is_not_called_for_planner_travel_times():
    provider = _UnverifiedRoutes()
    telemetry = {}
    matrix = await _travel(
        SimpleNamespace(session=_Session()),
        UUID("00000000-0000-0000-0000-000000000099"),
        [str(PLACE_A), str(PLACE_B)],
        _request(),
        routing_provider=provider,
        telemetry=telemetry,
    )

    assert provider.calls == []
    assert all(
        estimate.verified is False
        for (origin, destination), estimate in matrix.items()
        if origin != destination
    )
    assert telemetry["travel_time_provider_calls"] == 0
    assert telemetry["travel_time_fallback_legs"] == 4
