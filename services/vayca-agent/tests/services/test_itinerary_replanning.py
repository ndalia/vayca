from datetime import UTC, datetime

from vayca_agent.recommendation.models import SightseeingPreferences
from vayca_agent.services.itinerary_replanning import (
    _affected_items,
    _build_option,
    _candidate_options,
    _state_changes,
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


def _state_view(*, fixed_dinner=False, include_lunch=False):
    day = "2026-09-15"

    def item(
        item_id,
        title,
        kind,
        start,
        end,
        *,
        status="planned",
        editable=True,
        **extra,
    ):
        return {
            "id": item_id,
            "title": title,
            "kind": kind,
            "status": status,
            "editable": editable,
            "starts_local": f"{day}T{start:02d}:00",
            "ends_local": f"{day}T{end:02d}:00",
            "starts_at": f"{day}T{start:02d}:00:00+00:00",
            "ends_at": f"{day}T{end:02d}:00:00+00:00",
            "timezone": "UTC",
            **extra,
        }

    dinner_status = "booked" if fixed_dinner else "planned"
    dinner_editable = not fixed_dinner
    items = [
        item("past", "Past museum", "activity", 8, 9, status="completed"),
        item("current", "Current tour", "activity", 10, 12, status="in_progress"),
        item("flight", "Flight to Paris", "flight", 11, 12, status="booked", editable=False),
        item(
            "short-walk",
            "Short walk to cafe",
            "activity",
            15,
            16,
            travel_mode="walking",
            travel_minutes=5,
            walking_minutes=5,
        ),
        item(
            "long-walk",
            "Walking tour",
            "activity",
            16,
            18,
            travel_mode="walking",
            travel_minutes=35,
        ),
        item(
            "dinner",
            "Old dinner",
            "dining",
            19,
            20,
            status=dinner_status,
            editable=dinner_editable,
        ),
    ]
    if include_lunch:
        items.append(item("lunch", "Old lunch", "dining", 13, 14))
    return {
        "trip": {
            "starts_on": day,
            "ends_on": day,
            "timezone": "UTC",
            "destination": "Paris",
        },
        "items": items,
    }


def _sourced_options():
    return [
        {
            "title": "Ramen House",
            "kind": "dining",
            "location": "Paris",
            "source_url": "https://example.com/ramen",
            "source_title": "Source",
            "latitude": 48.85,
            "longitude": 2.30,
            "categories": ["ramen"],
            "cuisines": ["ramen"],
            "verification_level": "checked",
        },
        {
            "title": "Other Museum",
            "kind": "activity",
            "location": "Paris",
            "source_url": "https://example.com/museum",
            "source_title": "Source",
            "latitude": 48.851,
            "longitude": 2.301,
            "categories": ["museum"],
            "verification_level": "checked",
        },
        {
            "title": "Generic Cafe",
            "kind": "dining",
            "location": "Paris",
            "source_url": "https://example.com/cafe",
            "source_title": "Source",
            "latitude": 48.852,
            "longitude": 2.302,
            "categories": ["cafe"],
            "verification_level": "checked",
        },
    ]


def test_parser_covers_canonical_variants_without_turning_negation_into_intent():
    variants = (
        "I'm exhausted. I don't want to walk much anymore, and I'm craving ramen tonight.",
        "I am exhausted, without walking, and in the mood for ramen this evening.",
        "I'm tired, no walking, ramen at 13h.",
    )

    for text in variants:
        intent = parse_replan_request(text)
        assert intent is not None
        assert intent.tired and intent.less_walking
        assert intent.target_terms == ["ramen"]

    assert parse_replan_request("I'm not tired") is None
    assert parse_replan_request("I don't want ramen") is None
    assert parse_replan_request("I want a quieter afternoon") is None
    mixed = parse_replan_request("I'm tired, but I don't want to walk more; I want ramen at 13h.")
    assert mixed is not None
    assert mixed.less_walking and mixed.target_terms == ["ramen"]
    assert mixed.requested_minute == 13 * 60


def test_state_changes_preserve_progress_commitments_and_short_walks():
    view = _state_view()
    now = datetime(2026, 9, 15, 10, tzinfo=UTC)
    intent = parse_replan_request(
        "I'm exhausted. I don't want to walk much anymore, and I'm craving ramen tonight."
    )

    state, metadata = _state_changes(view, "2026-09-15", intent, now)

    assert [decision.item_id for decision in state.affected] == ["long-walk", "dinner"]
    assert [decision.item_id for decision in state.unaffected] == ["short-walk"]
    assert [decision.item_id for decision in state.preserved] == ["past", "current", "flight"]
    current_decision = next(
        decision for decision in state.preserved if decision.item_id == "current"
    )
    assert current_decision.reason == ("in_progress")
    short_walk_decision = next(
        decision for decision in state.unaffected if decision.item_id == "short-walk"
    )
    assert short_walk_decision.reason == ("no_changed_dependency")
    assert metadata.decisions_evaluated == 6
    assert metadata.decisions_invalidated == 2
    assert metadata.decisions_preserved == 4
    assert {preference.strength for preference in state.preferences} == {"hard", "strong"}
    assert all(preference.scope == "request" for preference in state.preferences)
    assert all(preference.source == "user_request" for preference in state.preferences)


def test_timed_food_target_only_invalidates_the_matching_meal_slot():
    view = _state_view(include_lunch=True)
    now = datetime(2026, 9, 14, 10, tzinfo=UTC)
    intent = parse_replan_request("I'm tired, no walking, ramen at 13h.")

    affected, preserved = _affected_items(view, "2026-09-15", intent, now)

    assert [item["id"] for item in affected] == ["long-walk", "lunch"]
    assert [item["id"] for item in preserved] == [
        "past",
        "current",
        "flight",
        "short-walk",
        "dinner",
    ]


def test_timed_food_target_fits_through_a_preserved_later_meal():
    options = _sourced_options()
    options[0]["regular_opening_hours"] = {
        "periods": [{"open": {"day": 2, "hour": 13}, "close": {"day": 2, "hour": 14}}]
    }
    view = _state_view(fixed_dinner=True, include_lunch=True)
    now = datetime(2026, 9, 14, 10, tzinfo=UTC)
    intent = parse_replan_request("I'm tired, no walking, ramen at 13h.")
    affected, preserved = _affected_items(view, "2026-09-15", intent, now)

    option = _build_option(
        options,
        view,
        preserved,
        affected,
        "2026-09-15",
        _draft(options),
        intent,
        "nearby",
        "proposal-lunch",
        now,
    )

    assert option is not None
    ramen = [plan for plan in option["plans"] if plan["kind"] == "dining"]
    assert len(ramen) == 1
    assert ramen[0]["title"] == "Ramen House"
    assert ramen[0]["starts_local"].startswith("2026-09-15T13:00")
    assert "Old dinner" in option["changes"]["preserved"]


def test_replan_keeps_target_meal_and_replacement_count_scoped():
    options = _sourced_options()
    view = _state_view()
    now = datetime(2026, 9, 14, 10, tzinfo=UTC)
    intent = parse_replan_request(
        "I'm exhausted. I don't want to walk much anymore, and I'm craving ramen tonight."
    )
    affected, preserved = _affected_items(view, "2026-09-15", intent, now)
    draft = _draft(options)

    option = _build_option(
        options,
        view,
        preserved,
        affected,
        "2026-09-15",
        draft,
        intent,
        "nearby",
        "proposal-ramen",
        now,
    )

    assert option is not None
    assert [item["id"] for item in affected] == ["long-walk", "dinner"]
    assert option["changes"]["removed"] == ["Walking tour", "Old dinner"]
    assert "Short walk to cafe" in option["changes"]["preserved"]
    assert any(
        plan["title"] == "Ramen House" and plan["kind"] == "dining" for plan in option["plans"]
    )
    assert all(plan["title"] != "Generic Cafe" for plan in option["plans"])
    assert len([plan for plan in option["plans"] if plan["kind"] == "dining"]) <= 1
    assert any("Travel time is estimated" in uncertainty for uncertainty in option["uncertainties"])


def test_fixed_target_meal_is_preserved_and_marked_unsatisfied():
    view = _state_view(fixed_dinner=True)
    now = datetime(2026, 9, 14, 10, tzinfo=UTC)
    intent = parse_replan_request("I'm tired and craving ramen tonight.")

    state, _ = _state_changes(view, "2026-09-15", intent, now)

    assert [decision.item_id for decision in state.affected] == ["long-walk"]
    assert [decision.item_id for decision in state.unsatisfied] == ["dinner"]
    dinner_decision = next(decision for decision in state.preserved if decision.item_id == "dinner")
    assert dinner_decision.reason == ("fixed_commitment_requested_target_unavailable")


def test_item_starting_now_is_in_progress_and_cannot_be_replanned():
    view = _state_view()
    now = datetime(2026, 9, 15, 10, tzinfo=UTC)
    intent = parse_replan_request("I'm tired and want less walking.")

    affected, preserved = _affected_items(view, "2026-09-15", intent, now)

    assert "current" not in {item["id"] for item in affected}
    assert "current" in {item["id"] for item in preserved}
