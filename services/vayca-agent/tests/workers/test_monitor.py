from __future__ import annotations

from datetime import UTC, datetime

from vayca_agent.domain.providers import FlightObservation
from vayca_agent.workers.monitor import fingerprint_for_observation, observation_changed


def test_monitor_fingerprint_only_changes_for_material_provider_updates() -> None:
    first = FlightObservation(
        flight_number="UA218",
        observed_at=datetime(2026, 9, 2, 12, 0, tzinfo=UTC),
        status="delayed",
        arrival_at=datetime(2026, 9, 2, 21, 5, tzinfo=UTC),
        delay_minutes=180,
        source="fake",
    )
    same_state_later = first.model_copy(
        update={"observed_at": datetime(2026, 9, 2, 12, 15, tzinfo=UTC)}
    )
    changed = first.model_copy(update={"delay_minutes": 240})
    fingerprint = fingerprint_for_observation(first, subject="UA218")

    assert observation_changed(fingerprint, same_state_later, subject="UA218") is False
    assert observation_changed(fingerprint, changed, subject="UA218") is True
