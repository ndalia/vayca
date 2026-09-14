from datetime import UTC, datetime

from vayca_agent.recommendation.models import SightseeingPreferences
from vayca_agent.services.itinerary_replanning import (
    _affected_items,
    _build_option,
    _candidate_options,
    parse_replan_request,
)


def _view():
    return {
        "trip": {
            "starts_on": "2026-09-15",
            "ends_on": "2026-09-15",
            "timezone": "UTC",
            "destination": "Paris",
        },
        "items": [
            {
                "id": "walk",
                "title": "Long walk",
                "kind": "activity",
                "status": "planned",
                "editable": True,
                "starts_local": "2026-09-15T13:00",
                "starts_at": "2026-09-15T13:00:00+00:00",
                "ends_at": "2026-09-15T14:00:00+00:00",
                "timezone": "UTC",
            },
            {
                "id": "dinner",
                "title": "Dinner",
                "kind": "dining",
                "status": "booked",
                "editable": True,
                "starts_local": "2026-09-15T19:00",
                "starts_at": "2026-09-15T19:00:00+00:00",
                "ends_at": "2026-09-15T20:00:00+00:00",
                "timezone": "UTC",
            },
        ],
    }


def _draft(options):
    return {
        "draft_id": "draft-1",
        "version": 1,
        "options": options,
        "itinerary": {
            "preferences": SightseeingPreferences(famous_share=0, stops_per_day=2).model_dump()
        },
    }


def test_replan_parser_is_request_scoped_and_keeps_named_commitment():
    intent = parse_replan_request("I'm tired. Make this afternoon easier, but keep dinner.")

    assert intent is not None
    assert intent.tired and intent.less_walking
    assert intent.preserve_terms == ["dinner"]
    assert (intent.window_start, intent.window_end) == (720, 1080)


def test_replan_parser_accepts_explicit_timed_commitment_request():
    intent = parse_replan_request(
        "Our train now gets in at 4:00. Please repair the afternoon, "
        "but keep our 7:30 dinner exactly as it is. Don't book or cancel anything."
    )

    assert intent is not None
    assert any("dinner" in term for term in intent.preserve_terms)
    assert (intent.window_start, intent.window_end) == (720, 1080)


def test_replan_reuses_sourced_options_inside_window_and_preserves_dinner():
    options = [
        {
            "title": f"Museum {index}",
            "kind": "activity",
            "location": "Paris",
            "source_url": f"https://example.com/{index}",
            "source_title": "Source",
            "latitude": 48.85 + index * 0.001,
            "longitude": 2.3,
            "categories": ["museum"],
            "verification_level": "checked",
        }
        for index in range(6)
    ]
    now = datetime(2026, 9, 14, 10, tzinfo=UTC)
    intent = parse_replan_request("I'm tired. Make this afternoon easier, but keep dinner.")
    affected, preserved = _affected_items(_view(), "2026-09-15", intent, now)

    option = _build_option(
        options,
        _view(),
        preserved,
        affected,
        "2026-09-15",
        _draft(options),
        intent,
        "nearby",
        "proposal-1",
        now,
    )

    assert [item["id"] for item in affected] == ["walk"]
    assert [item["id"] for item in preserved] == ["dinner"]
    assert option["changes"] == {
        "removed": ["Long walk"],
        "added": ["Museum 0"],
        "preserved": ["Dinner"],
    }
    assert option["plans"][0]["starts_local"].startswith("2026-09-15T12")
    assert option["plans"][0]["status"] == "planned"
    assert option["plans"][0]["provenance"]["source_url"] == "https://example.com/0"


def test_cheaper_replan_drops_known_expensive_options_but_keeps_unknown_costs_visible():
    intent = parse_replan_request("Make it cheaper")
    options = [
        {"title": "Splurge", "price_level": 4},
        {"title": "Unknown", "price_level": None},
        {"title": "Budget", "price_level": 2},
    ]

    assert [option["title"] for option in _candidate_options(options, intent)] == [
        "Unknown",
        "Budget",
    ]
