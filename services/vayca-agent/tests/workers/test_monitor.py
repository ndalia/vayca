from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from uuid import uuid4

from vayca_agent.domain.providers import FlightObservation
from vayca_agent.services.flight_alerts import flight_alert_for_change
from vayca_agent.workers.monitor import (
    MonitorChange,
    fingerprint_for_observation,
    observation_changed,
)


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


def test_flight_alerts_only_cover_material_transitions() -> None:
    now = datetime(2026, 9, 2, 12, 0, tzinfo=UTC)
    current = FlightObservation(
        flight_number="UA218",
        observed_at=now,
        status="delayed",
        delay_minutes=30,
        departure_gate="B12",
        source="fake",
    )
    change = MonitorChange(
        tenant_id=uuid4(),
        subscription_id=uuid4(),
        provider="fake",
        subject="UA218#2026-09-02",
        changed=True,
        fingerprint="next",
        observation=current,
        status=current.status,
        observed_at=now,
        previous_payload={"status": "scheduled", "delay_minutes": 0, "departure_gate": "A4"},
    )

    alert = flight_alert_for_change(change)
    assert alert is not None
    assert alert.event_type == "delay"
    assert "30 minutes" in alert.text
    assert flight_alert_for_change(replace(change, previous_payload=None)) is None

    unchanged = replace(change, previous_payload={"status": "delayed", "delay_minutes": 30})
    assert flight_alert_for_change(unchanged) is None

    gate_change = replace(
        change,
        previous_payload={"status": "delayed", "delay_minutes": 30, "departure_gate": "A4"},
        observation=current.model_copy(update={"status": "scheduled", "delay_minutes": 0}),
    )
    gate_alert = flight_alert_for_change(gate_change)
    assert gate_alert is not None
    assert gate_alert.event_type == "gate"

    cancelled = replace(
        change,
        previous_payload={"status": "scheduled", "delay_minutes": 0},
        observation=current.model_copy(
            update={"status": "cancelled", "delay_minutes": 0, "cancelled": True}
        ),
    )
    cancelled_alert = flight_alert_for_change(cancelled)
    assert cancelled_alert is not None
    assert cancelled_alert.event_type == "cancelled"
