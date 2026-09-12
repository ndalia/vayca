from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

from vayca_agent.services.planning_learning import derive_passive_planning_signals


def test_passive_signals_need_repeated_recent_evidence_and_decay():
    now = datetime(2026, 9, 12, tzinfo=UTC)
    events = [
        SimpleNamespace(
            created_at=now - timedelta(days=2),
            payload={
                "event_type": "saved",
                "context": {"walking_style": "clustered"},
            },
        ),
        SimpleNamespace(
            created_at=now - timedelta(days=10),
            payload={
                "event_type": "itinerary_added",
                "context": {"walking_style": "clustered"},
            },
        ),
        SimpleNamespace(
            created_at=now - timedelta(days=1),
            payload={
                "event_type": "saved",
                "context": {"neighborhood_strategy": "one_area"},
            },
        ),
    ]
    signals = derive_passive_planning_signals(events, now=now)
    assert signals["walking_style"]["value"] == "clustered"
    assert signals["walking_style"]["evidence_count"] == 2
    assert signals["walking_style"]["weight"] < 0.5
    assert "neighborhood_strategy" not in signals


def test_recent_rejection_can_cancel_a_passive_signal():
    now = datetime(2026, 9, 12, tzinfo=UTC)
    events = [
        SimpleNamespace(
            created_at=now - timedelta(days=1),
            payload={"event_type": "saved", "context": {"walking_style": "spread"}},
        ),
        SimpleNamespace(
            created_at=now - timedelta(days=1),
            payload={
                "event_type": "recommendation_rejected",
                "context": {"walking_style": "spread"},
            },
        ),
    ]
    assert derive_passive_planning_signals(events, now=now) == {}
