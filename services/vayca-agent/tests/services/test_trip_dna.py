from datetime import date
from types import SimpleNamespace
from uuid import uuid4

from vayca_agent.domain.context import ContextFact
from vayca_agent.domain.enums import TripItemKind
from vayca_agent.services.trip_dna import build_trip_dna


def test_trip_dna_accepts_compiled_facts_and_preserves_source_reference():
    fact = ContextFact(
        tenant_id=uuid4(),
        owner_person_id=uuid4(),
        subject_id=uuid4(),
        kind="cuisine",
        value={"text": "Japanese"},
        provenance={"source_type": "user_explicit", "source_id": "memory:123"},
    )
    trip = SimpleNamespace(
        id=uuid4(), destination="Amsterdam", starts_on=date(2026, 10, 1), ends_on=date(2026, 10, 4)
    )
    dna = build_trip_dna(trip, [], [fact])
    assert dna.explicit_preferences == ("Japanese",)
    assert dna.preference_keys == ("memory:123",)


def test_trip_dna_is_deterministic_and_ignores_cancelled_items_and_inferred_preferences():
    trip_id = uuid4()
    trip = SimpleNamespace(
        id=trip_id,
        destination="Amsterdam",
        starts_on=date(2026, 10, 1),
        ends_on=date(2026, 10, 4),
    )
    items = [
        SimpleNamespace(id=uuid4(), kind=TripItemKind.DINING, metadata_json={}),
        SimpleNamespace(id=uuid4(), kind=TripItemKind.ACTIVITY, metadata_json={}),
        SimpleNamespace(
            id=uuid4(),
            kind=TripItemKind.ACTIVITY,
            metadata_json={"plan_status": "cancelled"},
        ),
        SimpleNamespace(id=uuid4(), kind=TripItemKind.FLIGHT, metadata_json={}),
    ]
    preferences = [
        SimpleNamespace(
            preference_key="food_style",
            source="user_explicit",
            value={"text": "small local restaurants"},
        ),
        SimpleNamespace(
            preference_key="inferred_budget",
            source="agent_inferred",
            value={"text": "premium"},
        ),
        SimpleNamespace(
            preference_key="seat_preference",
            source="user_explicit",
            value={"text": "aisle"},
        ),
        SimpleNamespace(
            preference_key="note_private_context",
            source="user_explicit",
            value={"text": "private context that must stay out"},
        ),
    ]

    dna = build_trip_dna(trip, items, preferences)

    assert dna.version == "v1"
    assert dna.source_trip_id == trip_id
    assert dna.item_counts == (("activity", 1), ("dining", 1), ("flight", 1))
    assert dna.pace == "relaxed"
    assert dna.explicit_preferences == ("small local restaurants",)
    assert "small local restaurants" in dna.context()
    assert "premium" not in dna.context()
    assert "aisle" not in dna.context()
    assert "private context that must stay out" not in dna.context()
    assert str(trip_id) not in dna.context()
