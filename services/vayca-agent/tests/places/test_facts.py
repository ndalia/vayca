from datetime import UTC, datetime, timedelta

from vayca_agent.places.constraints import OpeningHours, OpeningInterval
from vayca_agent.places.facts import (
    FactObservation,
    can_visit,
    fact_can_visit,
    resolve_facts,
)


def test_resolution_prefers_current_evidence_but_keeps_stale_and_conflicts():
    now = datetime(2026, 9, 9, 12, tzinfo=UTC)
    stale = FactObservation(
        place_id="place-1",
        fact_type="price",
        value=4,
        source="old-provider",
        observed_at=now - timedelta(days=10),
        confidence=1,
    )
    current = FactObservation(
        place_id="place-1",
        fact_type="price_level",
        value=2,
        source="local-corpus",
        observed_at=now - timedelta(hours=1),
        confidence=0.6,
    )
    other_current = current.model_copy(update={"value": 3, "source": "editorial"})

    facts = resolve_facts([stale, current, other_current], now=now)

    assert facts.get("price").value == 2
    assert facts.get("price").known is True
    assert facts.get("price").stale is False
    assert {item.value for item in facts.contradictions["price_level"]} == {2, 3}
    assert len(facts.evidence["price_level"]) == 3


def test_unknown_price_is_not_filled_and_hours_delegate_to_constraints():
    now = datetime(2026, 9, 13, 23, 30, tzinfo=UTC)  # Sunday
    hours = OpeningHours(
        timezone="UTC",
        regular_hours={0: (OpeningInterval(open_minute=22 * 60, close_minute=26 * 60),)},
        confidence=0.95,
    )
    facts = resolve_facts(
        [
            FactObservation(
                place_id="place-1",
                fact_type="opening_hours",
                value=hours,
                source="fsq-demo",
                observed_at=now - timedelta(minutes=10),
                confidence=0.95,
            ),
            FactObservation(
                place_id="place-1",
                fact_type="cost_estimate",
                value=None,
                source="fsq-demo",
                observed_at=now - timedelta(minutes=10),
                confidence=0.9,
            ),
        ],
        now=now,
    )

    assert facts.get("cost_estimate").known is False
    assert fact_can_visit(facts, now, 60) is True
    assert can_visit(None, now, 60) is None


def test_stale_hours_are_unknown_even_when_the_value_is_present():
    now = datetime(2026, 9, 9, 12, tzinfo=UTC)
    facts = resolve_facts(
        [
            FactObservation(
                place_id="place-1",
                fact_type="hours",
                value={"regular_hours": {"3": [{"open_minute": 0, "close_minute": 1_440}]}},
                source="old-provider",
                observed_at=now - timedelta(days=2),
                expires_at=now - timedelta(minutes=1),
                confidence=1,
            )
        ],
        now=now,
    )

    assert facts.get("opening_hours").stale is True
    assert facts.get("opening_hours").known is False
    assert fact_can_visit(facts, now, 30) is None


def test_resolution_accepts_a_stored_fact_mapping_with_extra_columns():
    now = datetime(2026, 9, 9, 12, tzinfo=UTC)
    facts = resolve_facts(
        [
            {
                "id": "fact-1",
                "tenant_id": "tenant-1",
                "place_id": "place-1",
                "fact_type": "rating",
                "value_json": 4.5,
                "source": "fsq",
                "observed_at": now,
                "freshness_expires_at": now + timedelta(days=1),
                "confidence": 0.9,
                "provenance_json": {"release_id": "demo"},
                "durable": True,
                "ephemeral": False,
            }
        ],
        now=now,
    )

    assert facts.get("rating").value == 4.5
    assert facts.get("rating").known is True
