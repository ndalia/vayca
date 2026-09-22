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


def test_monitor_fingerprint_covers_operational_state_not_poll_timestamps() -> None:
    first = FlightObservation(
        flight_number="UA218",
        observed_at=datetime(2026, 9, 2, 12, 0, tzinfo=UTC),
        status="scheduled",
        scheduled_departure_at=datetime(2026, 9, 2, 18, 0, tzinfo=UTC),
        estimated_departure_at=datetime(2026, 9, 2, 18, 0, tzinfo=UTC),
        departure_terminal="1",
        departure_gate="A4",
        arrival_baggage_belt="6",
        source="fake",
    )
    fingerprint = fingerprint_for_observation(first, subject="UA218#2026-09-02")

    assert (
        fingerprint_for_observation(
            first.model_copy(
                update={
                    "observed_at": datetime(2026, 9, 2, 12, 15, tzinfo=UTC),
                    "last_updated": datetime(2026, 9, 2, 12, 15, tzinfo=UTC),
                    "fetched_at": datetime(2026, 9, 2, 12, 15, tzinfo=UTC),
                }
            ),
            subject="UA218#2026-09-02",
        )
        == fingerprint
    )
    for field, value in (
        ("estimated_departure_at", datetime(2026, 9, 2, 18, 30, tzinfo=UTC)),
        ("departure_gate", "B12"),
        ("departure_terminal", "2"),
        ("arrival_baggage_belt", "7"),
        ("cancelled", True),
        ("diverted", True),
    ):
        assert (
            observation_changed(
                fingerprint,
                first.model_copy(update={field: value}),
                subject="UA218#2026-09-02",
            )
            is True
        )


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

    diverted = replace(
        change,
        previous_payload={"status": "scheduled", "diverted": False},
        observation=current.model_copy(
            update={"status": "diverted", "delay_minutes": 0, "diverted": True}
        ),
    )
    diverted_alert = flight_alert_for_change(diverted)
    assert diverted_alert is not None
    assert diverted_alert.event_type == "diverted"


def test_flight_alerts_preserve_reversible_gate_transitions() -> None:
    now = datetime(2026, 9, 2, 12, 0, tzinfo=UTC)

    def change(previous_gate: str, current_gate: str, sequence: int) -> MonitorChange:
        current = FlightObservation(
            flight_number="UA218",
            observed_at=now,
            status="scheduled",
            departure_gate=current_gate,
            source="fake",
        )
        return MonitorChange(
            tenant_id=uuid4(),
            subscription_id=uuid4(),
            provider="fake",
            subject="UA218#2026-09-02",
            changed=True,
            fingerprint=f"gate-{current_gate}",
            observation=current,
            status=current.status,
            observed_at=now,
            previous_payload={"status": "scheduled", "departure_gate": previous_gate},
            state_sequence=sequence,
        )

    to_b = flight_alert_for_change(change("A4", "B12", 2))
    back_to_a = flight_alert_for_change(change("B12", "A4", 3))

    assert to_b is not None and to_b.event_type == "gate"
    assert to_b.details == {
        "field": "departure_gate",
        "previous": "A4",
        "current": "B12",
    }
    assert back_to_a is not None and back_to_a.event_type == "gate"
    assert back_to_a.details == {
        "field": "departure_gate",
        "previous": "B12",
        "current": "A4",
    }
