import httpx
import pytest

from vayca_agent.recommendation import (
    GooglePlacesProvider,
    RecommendationRequest,
    TripContext,
    default_engine,
    default_pack_loader,
)
from vayca_agent.recommendation.models import SightseeingPreferences
from vayca_agent.services.sightseeing import (
    QUESTIONS,
    _opening_windows,
    build_day_draft,
    parse_answer,
    planning_questions,
)


def example_view():
    return {"trip": {"starts_on": "2026-10-01", "ends_on": "2026-10-10"}, "items": []}


def example_options():
    return [
        {
            "title": f"Place {i}",
            "place_id": str(i),
            "source_url": f"https://example.com/{i}",
            "discovery_lane": "famous" if i < 40 else "local",
            "latitude": 48.85 + (i % 10) * 0.001,
            "longitude": 2.3 + (i // 10) * 0.001,
        }
        for i in range(80)
    ]


@pytest.mark.parametrize("pace,expected", [(3, 30), (5, 50)])
def test_ten_days_scale_distinct_places_and_respect_mix(pace, expected):
    options = example_options()
    options.append(options[0])
    draft = build_day_draft(
        options, example_view(), SightseeingPreferences(famous_share=0.6, stops_per_day=pace)
    )
    indices = [i for day in draft["days"] for i in day["option_indices"]]
    assert len(indices) == len(set(indices)) == expected
    assert draft["famous_count"] == round(expected * 0.6)
    assert len(draft["days"]) == 10
    assert all(len(day["option_indices"]) == pace for day in draft["days"])


def test_geographic_groups_preserve_existing_plans_and_report_shortfalls():
    view = example_view()
    view["trip"]["ends_on"] = "2026-10-02"
    view["items"] = [
        {
            "id": "existing",
            "title": "Place 0",
            "kind": "activity",
            "status": "planned",
            "starts_local": "2026-10-01T12:00",
        }
    ]
    options = example_options()[:6]
    for option in options[3:]:
        option["latitude"] += 1  # distant second cluster
    options.append({**options[1], "place_id": "unknown", "latitude": None})
    draft = build_day_draft(options, view, SightseeingPreferences(famous_share=1, stops_per_day=3))
    assert draft["target_count"] == draft["planned_count"] == 5
    assert set(draft["days"][0]["option_indices"]) == {1, 2}
    assert set(draft["days"][1]["option_indices"]) == {3, 4, 5}
    assert draft["days"][0]["existing_item_ids"] == ["existing"]
    short = build_day_draft(
        options[:2], view, SightseeingPreferences(famous_share=1, stops_per_day=3)
    )
    assert short["planned_count"] == 1
    assert sum(day["unfilled_stops"] for day in short["days"]) == 4


def test_provider_aliases_for_one_venue_are_not_scheduled_twice():
    view = example_view()
    view["trip"]["ends_on"] = "2026-10-01"
    options = [
        {
            "title": "Hortus Botanicus",
            "place_id": "provider-a",
            "source_url": "https://example.com/hortus-a",
            "latitude": 52.3667,
            "longitude": 4.9071,
        },
        {
            "title": "Hortus Botanicus",
            "place_id": "provider-b",
            "source_url": "https://example.com/hortus-b",
            "latitude": 52.3669,
            "longitude": 4.9073,
        },
        {
            "title": "Rijksmuseum",
            "place_id": "rijksmuseum",
            "source_url": "https://example.com/rijksmuseum",
            "latitude": 52.3600,
            "longitude": 4.8852,
        },
    ]

    draft = build_day_draft(options, view, SightseeingPreferences(famous_share=1, stops_per_day=2))

    selected = draft["days"][0]["option_indices"]
    assert len(selected) == 2
    assert sum(options[index]["title"] == "Hortus Botanicus" for index in selected) == 1


def test_walking_limit_can_switch_long_legs_to_transit():
    view = example_view()
    view["trip"]["ends_on"] = "2026-10-01"
    options = example_options()[:2]
    options[1]["latitude"] = 48.87
    draft = build_day_draft(
        options,
        view,
        SightseeingPreferences(
            famous_share=1,
            stops_per_day=2,
            transport_mode="walking",
            walking_style="clustered",
            max_walk_minutes=10,
            metro_preference="longer_gaps",
            neighborhood_strategy="one_area",
        ),
    )
    assert draft["days"][0]["schedule"][1]["travel_mode"] == "transit"
    assert draft["days"][0]["schedule"][1]["travel_minutes"] > 10


def test_verified_route_metadata_is_preserved_on_each_transfer():
    view = example_view()
    view["trip"]["ends_on"] = "2026-10-01"
    options = example_options()[:2]
    draft = build_day_draft(
        options,
        view,
        SightseeingPreferences(famous_share=1, stops_per_day=2),
        route_matrix={
            (0, 1): {
                "duration_minutes": 47,
                "source": "google_routes",
                "verified": True,
            }
        },
    )
    day = draft["days"][0]
    assert day["cluster_label"].startswith("Near ")
    assert day["cluster_reason"] in {"walkability", "nearby_stops"}
    assert day["transfers"] == [
        {
            "from_option_index": 0,
            "to_option_index": 1,
            "minutes": 47,
            "mode": "walking",
            "source": "google_routes",
            "verified": True,
        }
    ]
    assert day["schedule"][1]["travel_minutes"] == 47
    assert day["schedule"][1]["travel_verified"] is True


def test_shopping_goal_keeps_a_shopping_stop_in_the_draft():
    view = example_view()
    view["trip"]["ends_on"] = "2026-10-01"
    options = example_options()[:4]
    options[0]["search_interest"] = "shopping"
    draft = build_day_draft(
        options,
        view,
        SightseeingPreferences(famous_share=1, stops_per_day=2, shopping_interests="leather goods"),
    )
    assert 0 in draft["days"][0]["option_indices"]


def test_answers_accept_explicit_weights_and_pace_without_guessing():
    assert parse_answer(QUESTIONS[0], "I want 70% famous and 30% niche") == 0.7
    assert parse_answer(QUESTIONS[0], "80% local") == pytest.approx(0.2)
    assert parse_answer(QUESTIONS[1], "5 things per day") == 5
    assert parse_answer(QUESTIONS[1], "balanced") == 3
    assert parse_answer(QUESTIONS[1], "many") is None
    assert parse_answer(QUESTIONS[0], "101% famous") is None
    assert parse_answer(QUESTIONS[1], "", -1) is None


def test_dynamic_planning_buttons_fit_whatsapp_title_limit():
    questions = planning_questions("Paris", {"food_preferences": "vegetarian"})
    assert max(len(option) for question in questions for option in question["options"]) <= 20


def test_outlying_sight_does_not_leave_city_days_empty_when_reserves_exist():
    options = example_options()
    options[0]["latitude"] = 49.9
    draft = build_day_draft(
        options, example_view(), SightseeingPreferences(famous_share=0.5, stops_per_day=5)
    )
    indices = [i for day in draft["days"] for i in day["option_indices"]]
    assert draft["planned_count"] == 50
    assert 0 not in indices


def test_day_trip_options_are_opt_in_and_use_a_full_day_block():
    view = example_view()
    view["trip"].update(destination="Paris", ends_on="2026-10-01")
    option = {
        "title": "Versailles Palace",
        "place_id": "versailles",
        "source_url": "https://example.com/versailles",
        "location": "Versailles, France",
        "discovery_lane": "local",
        "day_trip": True,
        "latitude": 48.8049,
        "longitude": 2.1204,
    }
    stays_local = build_day_draft(
        [option], view, SightseeingPreferences(famous_share=1, stops_per_day=1)
    )
    assert stays_local["planned_count"] == 0

    includes_day_trip = build_day_draft(
        [option],
        view,
        SightseeingPreferences(
            famous_share=1, stops_per_day=1, day_trip_preference="include_day_trips"
        ),
    )
    assert includes_day_trip["planned_count"] == 1
    assert includes_day_trip["days"][0]["schedule"][0]["visit_minutes"] == 300


def test_requested_meals_are_separate_items_and_breakfast_can_start_before_activities():
    view = example_view()
    view["trip"]["ends_on"] = "2026-10-01"
    options = example_options()[:2]
    options.extend(
        {
            **example_options()[index],
            "kind": "dining",
            "title": f"Restaurant {index}",
            "place_id": f"restaurant-{index}",
            "categories": ["restaurant"],
        }
        for index in range(2, 5)
    )
    draft = build_day_draft(
        options,
        view,
        SightseeingPreferences(
            famous_share=1,
            stops_per_day=2,
            food_preferences="local food",
            meal_slots=["breakfast", "lunch", "dinner"],
        ),
    )

    day = draft["days"][0]
    meals = [item for item in day["schedule"] if item.get("meal")]
    assert day["anchor_count"] == 2
    assert day["meal_count"] == 3
    assert [item["meal"] for item in meals] == ["breakfast", "lunch", "dinner"]
    assert meals[0]["starts_local"].endswith("T07:30")
    assert not day["open_meal_windows"]


def test_missing_meal_sources_leave_explicit_open_windows():
    view = example_view()
    view["trip"]["ends_on"] = "2026-10-01"
    draft = build_day_draft(
        [],
        view,
        SightseeingPreferences(
            famous_share=1,
            stops_per_day=2,
            food_preferences="local food",
            meal_slots=["lunch", "dinner"],
        ),
    )

    day = draft["days"][0]
    assert [item["meal"] for item in day["open_meal_windows"]] == ["lunch", "dinner"]
    assert day["unfilled_stops"] == 4


def test_scheduler_relaxes_cluster_only_after_the_day_has_no_local_fit():
    view = example_view()
    view["trip"]["ends_on"] = "2026-10-01"
    options = example_options()[:3]
    options[1]["latitude"] = 48.95
    options[2]["latitude"] = 49.05
    draft = build_day_draft(
        options,
        view,
        SightseeingPreferences(famous_share=1, stops_per_day=3, transport_mode="transit"),
    )
    assert draft["planned_count"] == 3
    assert any("farther apart" in warning for warning in draft["days"][0]["warnings"])


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "interests",
    [
        ["culture"],
        ["food"],
        ["outdoors"],
        ["food", "outdoors"],
        ["culture", "food", "outdoors"],
    ],
)
async def test_google_planning_retrieves_multiple_categories_with_bounded_calls(interests):
    queries = []

    def respond(request):
        import json

        query = json.loads(request.content)
        if query["textQuery"] == "Paris":
            return httpx.Response(
                200,
                json={
                    "places": [
                        {
                            "displayName": {"text": "Paris"},
                            "formattedAddress": "Paris, France",
                            "types": ["locality"],
                            "location": {"latitude": 48.85, "longitude": 2.3},
                            "viewport": {
                                "low": {"latitude": 48.7, "longitude": 2.1},
                                "high": {"latitude": 49.0, "longitude": 2.5},
                            },
                        }
                    ]
                },
            )
        assert "places.regularOpeningHours" in request.headers["X-Goog-FieldMask"]
        assert "locationRestriction" in query
        queries.append(query)
        return httpx.Response(
            200,
            json={
                "places": [
                    {
                        "id": f"{len(queries)}-{i}",
                        "displayName": {"text": f"Place {len(queries)}-{i}"},
                        "location": {"latitude": 48.85, "longitude": 2.3},
                        "regularOpeningHours": {"periods": [{"open": {"day": 0}}]},
                    }
                    for i in range(20)
                ]
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        provider = GooglePlacesProvider("test-key", client=client)
        result = await default_engine().recommend(
            provider,
            RecommendationRequest(
                query="Plan my Paris sightseeing",
                entity_type="any",
                limit=100,
                context=TripContext(destination="Paris"),
                provider_call_budget=9,
                sightseeing=SightseeingPreferences(
                    famous_share=0.5, stops_per_day=5, interests=interests
                ),
            ),
            default_pack_loader().load("general"),
        )
    places = [item.place for item in result.candidate_evaluations]
    assert len(queries) == 8
    assert provider.last_search_provider_calls == 9
    assert len(places) == result.retrieved_count == 160
    assert {p.metadata["discovery_lane"] for p in places} == {"famous", "local"}
    assert all(q["pageSize"] == 20 and q["textQuery"].endswith("in Paris") for q in queries)
    assert all(p.metadata["regular_opening_hours"] for p in places)
    assert {p.metadata["search_interest"] for p in places} == set(interests)
    text = " ".join(q["textQuery"] for q in queries)
    assert ("museums" in text) == ("culture" in interests)
    assert ("food" in text) == ("food" in interests)
    assert ("gardens" in text) == ("outdoors" in interests)


def test_interests_accept_combinations_but_do_not_guess_negative_or_unknown_answers():
    from pydantic import ValidationError

    from vayca_agent.recommendation.providers import _request_cache_key

    question = QUESTIONS[2]
    assert parse_answer(question, "I love museums and parks") == ["culture", "outdoors"]
    assert parse_answer(question, "food & local life") == ["food"]
    assert parse_answer(question, "a bit of everything") == ["culture", "food", "outdoors"]
    assert parse_answer(question, "", 2) == ["outdoors"]
    assert parse_answer(question, "I don't like museums") is None
    assert parse_answer(question, "museums and scuba diving") is None
    assert parse_answer(question, "what is the weather in Paris?") is None
    base = SightseeingPreferences(famous_share=0.5, stops_per_day=3)
    assert base.interests == ["culture", "food", "outdoors"]  # Older saved drafts still load.
    for interests in ([], ["unknown"]):
        with pytest.raises(ValidationError):
            SightseeingPreferences(famous_share=0.5, stops_per_day=3, interests=interests)
    request = RecommendationRequest(query="Plan Paris", entity_type="any", sightseeing=base)
    food = request.model_copy(
        update={
            "sightseeing": SightseeingPreferences(
                famous_share=0.5, stops_per_day=3, interests=["food"]
            )
        }
    )
    assert _request_cache_key(request, 100) != _request_cache_key(food, 100)


def test_timed_drafts_respect_hours_durations_meals_and_reuse_closed_candidates_later():
    view = example_view()
    view["trip"]["ends_on"] = "2026-10-02"
    options = example_options()[:10]
    for option in options:
        option["categories"] = ["museum"]
        option["regular_opening_hours"] = {
            "periods": [{"open": {"day": 5, "hour": 9}, "close": {"day": 5, "hour": 18}}]
        }
    draft = build_day_draft(options, view, SightseeingPreferences(famous_share=1, stops_per_day=5))
    assert draft["days"][0]["schedule"] == []  # Closed Thursday, retained for Friday.
    schedule = draft["days"][1]["schedule"]
    assert len(schedule) == 3  # Five two-hour visits cannot fit a nine-hour day.
    assert draft["planned_count"] == 3
    for stop in schedule:
        assert stop["visit_minutes"] == 120
        assert stop["hours_status"] == "regular_hours"
        assert stop["ends_local"] <= "2026-10-02T18:00"
        assert (
            stop["ends_local"] <= "2026-10-02T12:30" or stop["starts_local"] >= "2026-10-02T13:30"
        )
    assert schedule[1]["travel_minutes"] > 0


def test_existing_bookings_block_time_across_midnight_in_trip_timezone_without_mutation():
    from copy import deepcopy

    view = example_view()
    view["trip"].update(ends_on="2026-10-01", timezone="Europe/Paris")
    view["items"] = [
        {
            "id": "flight",
            "title": "Overnight flight",
            "kind": "flight",
            "status": "planned",
            "starts_at": "2026-09-30T22:00:00+00:00",
            "ends_at": "2026-10-01T08:00:00+00:00",
            "starts_local": "2026-09-30T15:00",
            "ends_local": "2026-10-01T10:00",
        },
        {
            "id": "lunch",
            "title": "Lunch booking",
            "kind": "dining",
            "status": "planned",
            "starts_local": "2026-10-01T12:00",
            "ends_local": "2026-10-01T14:00",
        },
        {
            "id": "hotel",
            "title": "Hotel",
            "kind": "hotel",
            "status": "planned",
            "starts_local": "2026-10-01T00:00",
            "ends_local": "2026-10-02T23:00",
        },
    ]
    original = deepcopy(view)
    draft = build_day_draft(
        example_options(), view, SightseeingPreferences(famous_share=1, stops_per_day=5)
    )
    day = draft["days"][0]
    assert day["existing_item_ids"] == ["flight", "lunch"]
    assert day["schedule"][0]["starts_local"] == "2026-10-01T14:30"
    assert day["schedule"][0]["travel_source"] == "unknown_transfer"
    assert day["schedule"][0]["travel_minutes"] is None
    assert len(day["schedule"]) == 3
    assert day["warnings"]
    assert view == original
    del view["items"][0]["ends_at"]
    del view["items"][0]["ends_local"]
    draft = build_day_draft(
        example_options(), view, SightseeingPreferences(famous_share=1, stops_per_day=5)
    )
    assert draft["planned_count"] == 0  # Unknown flight end is not free time.


@pytest.mark.parametrize(
    "periods,day,windows,status",
    [
        ([{"open": {"day": 0}}], "2026-10-01", [(0, 1440)], "regular_hours"),
        (
            [{"open": {"day": 6, "hour": 22}, "close": {"day": 0, "hour": 10}}],
            "2026-10-04",
            [(0, 600)],
            "regular_hours",
        ),
        ([], "2026-10-01", [], "regular_hours"),
        ([{"open": {"day": 4, "hour": 25}}], "2026-10-01", [(0, 1440)], "unknown"),
        ([{"open": {}}], "2026-10-01", [(0, 1440)], "unknown"),
        (None, "2026-10-01", [(0, 1440)], "unknown"),
    ],
)
def test_regular_hours_handle_week_wrap_and_missing_evidence(periods, day, windows, status):
    assert _opening_windows({"regular_opening_hours": {"periods": periods}}, day) == (
        windows,
        status,
    )


def test_paris_draft_prioritizes_must_sees_and_fits_nearby_vegetarian_lunch_with_transport():
    from vayca_agent.recommendation.geography import in_destination
    from vayca_agent.services.sightseeing import planning_questions, travel_minutes

    assert not in_destination({"location": "1 Paris Street, London, UK"}, "Paris")
    assert in_destination({"location": "10 Rue Example, 75007 Paris, France"}, "Paris")

    assert len(planning_questions(None)) == 13
    assert all(parse_answer(question, "cancel") is None for question in QUESTIONS)
    questions = planning_questions("Paris")
    assert parse_answer(questions[3], "vegetarian Indian food") == "vegetarian Indian food"
    assert parse_answer(questions[3], "no meals") == "skip meal stops"
    assert parse_answer(questions[4], "bus") == "bus"
    assert parse_answer(questions[4], "Uber") == "driving"
    assert parse_answer(questions[5], "1, 2") == ["Eiffel Tower", "Louvre Museum"]
    assert parse_answer(questions[5], "99") is None
    assert parse_answer(questions[5], "skip") == []
    by_key = {question["key"]: question for question in planning_questions("Paris")}
    assert parse_answer(by_key["plan_description"], "markets and quiet cafes") == (
        "markets and quiet cafes"
    )
    vegetarian = planning_questions("Paris", {"food_preferences": "vegetarian Indian food"})
    assert [question["key"] for question in vegetarian] == [
        "famous_share",
        "stops_per_day",
        "interests",
        "food_preferences",
        "vegetarian_scope",
        "local_cuisine",
        "meal_location_preference",
        "transport_mode",
        "must_see",
        "plan_description",
        "walking_style",
        "max_walk_minutes",
        "metro_preference",
        "neighborhood_strategy",
        "shopping_interests",
        "day_trip_preference",
    ]
    dynamic = {question["key"]: question for question in vegetarian}
    assert parse_answer(dynamic["vegetarian_scope"], "Pure vegetarian/vegan only") == "strict"
    assert parse_answer(dynamic["local_cuisine"], "Yes, local cuisine") == "local"
    assert parse_answer(dynamic["meal_location_preference"], "Destination picks") == (
        "destination_restaurants"
    )
    assert parse_answer(dynamic["walking_style"], "One walkable cluster") == "clustered"
    assert parse_answer(dynamic["max_walk_minutes"], "Up to 20 minutes") == 20
    assert parse_answer(dynamic["metro_preference"], "Whenever it saves time") == "time_saver"
    assert (
        parse_answer(dynamic["neighborhood_strategy"], "One neighborhood at a time") == "one_area"
    )
    assert parse_answer(dynamic["shopping_interests"], "leather goods and markets") == (
        "leather goods and markets"
    )
    view = example_view()
    view["trip"].update(destination="Paris", ends_on="2026-10-01", timezone="Europe/Paris")
    options = example_options()[:5]
    for option in options:
        option.update(location="Paris, France", kind="activity")
    options[4]["title"] = "Must-see garden"
    options += [
        {
            **options[0],
            "place_id": "london",
            "title": "London museum",
            "location": "London, UK",
            "latitude": 51.5,
            "longitude": -0.12,
        },
        {
            **options[0],
            "place_id": "food",
            "title": "Vegetarian lunch",
            "kind": "dining",
            "source_url": "https://example.com/lunch",
            "dietary_features": ["vegetarian"],
        },
        {**options[0], "place_id": "other-food", "title": "Unknown menu", "kind": "dining"},
    ]
    preferences = SightseeingPreferences(
        famous_share=1,
        stops_per_day=3,
        food_preferences="vegetarian",
        transport_mode="transit",
        must_see=["Must-see garden", "Missing sight"],
    )
    draft = build_day_draft(options, view, preferences)
    assert draft["planned_count"] == draft["target_count"] == 4
    day = draft["days"][0]
    assert (
        4 in day["option_indices"]
        and 5 not in day["option_indices"]
        and 7 not in day["option_indices"]
    )
    meal = next(stop for stop in day["schedule"] if stop.get("meal"))
    assert meal["option_index"] == 6
    assert "T12:00" <= meal["starts_local"][10:] < meal["ends_local"][10:] <= "T14:00"
    assert draft["unfulfilled_must_see"] == ["Missing sight"]
    assert all(stop["travel_mode"] in {"transit", "walking"} for stop in day["schedule"])
    assert all(
        a["ends_local"] <= b["starts_local"] for a, b in zip(day["schedule"], day["schedule"][1:])
    )
    far = {**options[0], "latitude": 48.87}
    assert travel_minutes(options[0], far, "walking") > travel_minutes(options[0], far, "driving")
    options[6]["dietary_features"] = []
    without_food = build_day_draft(options, view, preferences)
    assert without_food["planned_count"] == 3
    assert any("Lunch left open" in warning for warning in without_food["days"][0]["warnings"])


@pytest.mark.asyncio
async def test_google_city_boundary_rejects_london_even_when_search_returns_it_for_paris():
    import json

    queries = []
    bounds = {
        "low": {"latitude": 48.7, "longitude": 2.1},
        "high": {"latitude": 49.0, "longitude": 2.5},
    }

    def respond(request):
        data = json.loads(request.content)
        queries.append(data)
        if data["textQuery"] == "Paris":
            return httpx.Response(
                200,
                json={
                    "places": [
                        {
                            "displayName": {"text": "Paris"},
                            "types": ["locality"],
                            "location": {"latitude": 48.85, "longitude": 2.3},
                            "viewport": bounds,
                        }
                    ]
                },
            )
        assert data["locationRestriction"] == {"rectangle": bounds}
        place = {
            "id": "paris",
            "displayName": {"text": "Paris garden"},
            "formattedAddress": "Paris, France",
            "primaryType": "park",
            "editorialSummary": {"text": "A riverside garden with shaded paths."},
            "location": {"latitude": 48.85, "longitude": 2.3},
        }
        return httpx.Response(
            200,
            json={
                "places": [
                    place,
                    {
                        **place,
                        "id": "london",
                        "displayName": {"text": "London garden"},
                        "location": {"latitude": 51.5, "longitude": -0.12},
                    },
                    {**place, "id": "missing", "location": {}},
                ]
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        provider = GooglePlacesProvider("test-key", client=client)
        request = RecommendationRequest(
            query="Plan Paris",
            entity_type="any",
            context=TripContext(destination="Paris"),
            provider_call_budget=8,
            sightseeing=SightseeingPreferences(
                famous_share=0.5,
                stops_per_day=3,
                food_preferences="vegetarian",
                must_see=["Louvre Museum"],
            ),
        )
        places = await provider.search(request, limit=20)
        assert places and all(place.name == "Paris garden" for place in places)
        assert all(place.metadata["destination_scope"]["bounds"] == bounds for place in places)
        assert places[0].description == "A riverside garden with shaded paths."
        assert any("vegetarian restaurants" in query["textQuery"] for query in queries)
        assert any("Louvre Museum in Paris" == query["textQuery"] for query in queries)
        assert len(queries) == provider.last_search_provider_calls == 8
        assert provider.last_search_provider_failures == 0


@pytest.mark.asyncio
async def test_google_day_trip_search_is_bounded_and_opt_in():
    import json

    from vayca_agent.recommendation.geography import expanded_bounds

    bounds = {
        "low": {"latitude": 48.7, "longitude": 2.1},
        "high": {"latitude": 49.0, "longitude": 2.5},
    }
    queries = []

    def respond(request):
        data = json.loads(request.content)
        query = data["textQuery"]
        if query == "Paris":
            return httpx.Response(
                200,
                json={
                    "places": [
                        {
                            "displayName": {"text": "Paris"},
                            "types": ["locality"],
                            "location": {"latitude": 48.85, "longitude": 2.3},
                            "viewport": bounds,
                        }
                    ]
                },
            )
        queries.append(data)
        if "nearby day trips" in query:
            places = [
                {
                    "id": "versailles",
                    "displayName": {"text": "Versailles Palace"},
                    "formattedAddress": "Versailles, France",
                    "primaryType": "tourist_attraction",
                    "types": ["tourist_attraction"],
                    "location": {"latitude": 49.1, "longitude": 2.3},
                }
            ]
        else:
            places = [
                {
                    "id": "paris-garden",
                    "displayName": {"text": "Paris Garden"},
                    "formattedAddress": "Paris, France",
                    "primaryType": "park",
                    "types": ["park"],
                    "location": {"latitude": 48.85, "longitude": 2.3},
                },
                {
                    "id": "paris-museum",
                    "displayName": {"text": "Paris Museum"},
                    "formattedAddress": "Paris, France",
                    "primaryType": "museum",
                    "types": ["museum"],
                    "location": {"latitude": 48.86, "longitude": 2.31},
                },
            ]
        return httpx.Response(200, json={"places": places})

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        provider = GooglePlacesProvider("test-key", client=client)
        places = await provider.search(
            RecommendationRequest(
                query="Plan Paris",
                entity_type="any",
                context=TripContext(destination="Paris"),
                provider_call_budget=4,
                sightseeing=SightseeingPreferences(
                    famous_share=0,
                    stops_per_day=1,
                    interests=["culture"],
                    day_trip_preference="include_day_trips",
                ),
            ),
            limit=2,
        )

    day_trips = [place for place in places if place.metadata.get("day_trip")]
    assert len(day_trips) == 1
    assert queries[0]["locationRestriction"]["rectangle"] == expanded_bounds(bounds)
    assert all(place.metadata["destination_scope"]["bounds"] == bounds for place in places)


@pytest.mark.asyncio
@pytest.mark.parametrize("quality,expected_calls", [(True, 3), (False, 7)])
async def test_progressive_search_stops_only_after_eligible_varied_candidates(
    quality, expected_calls
):
    import json

    queries = []

    def respond(request):
        query = json.loads(request.content)["textQuery"]
        fields = set(request.headers["X-Goog-FieldMask"].split(","))
        queries.append(query)
        if query == "Paris":
            assert "places.rating" not in fields
            return httpx.Response(
                200,
                json={
                    "places": [
                        {
                            "displayName": {"text": "Paris"},
                            "types": ["locality"],
                            "location": {"latitude": 48.85, "longitude": 2.3},
                            "viewport": {
                                "low": {"latitude": 48.7, "longitude": 2.1},
                                "high": {"latitude": 49.0, "longitude": 2.5},
                            },
                        }
                    ]
                },
            )
        assert "places.editorialSummary" not in fields
        assert "places.servesVegetarianFood" not in fields
        assert "places.priceLevel" not in fields
        assert {"places.rating", "places.regularOpeningHours"} <= fields
        names = (
            ["Amber Museum", "Birch Monument"]
            if "famous" in query
            else ["Cedar Gallery", "Dahlia Museum"]
        )
        return httpx.Response(
            200,
            json={
                "places": [
                    {
                        "id": name,
                        "displayName": {"text": name},
                        "formattedAddress": f"{index} Example Road, Paris",
                        "primaryType": "museum",
                        "types": ["museum"],
                        "location": {"latitude": 48.8 + index * 0.01, "longitude": 2.3},
                        "businessStatus": "OPERATIONAL",
                        "rating": 5 if quality else 1,
                        "userRatingCount": 5000,
                        "regularOpeningHours": {"periods": []},
                    }
                    for index, name in enumerate(names)
                ]
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        provider = GooglePlacesProvider("test-key", client=client)
        result = await default_engine().recommend(
            provider,
            RecommendationRequest(
                query="Plan Paris",
                entity_type="any",
                limit=4,
                context=TripContext(destination="Paris"),
                provider_call_budget=7,
                sightseeing=SightseeingPreferences(
                    famous_share=0.5, stops_per_day=2, interests=["culture"]
                ),
            ),
            default_pack_loader().load("general"),
        )
    assert len(queries) == result.provider_calls == expected_calls
    assert len(result.results) == (4 if quality else 0)
    assert len({place.place.id for place in result.results}) == len(result.results)


@pytest.mark.asyncio
async def test_food_search_only_requests_premium_diet_field_when_needed():

    from vayca_agent.recommendation import RecommendationConstraints

    fields = []

    def respond(request):
        fields.append(set(request.headers["X-Goog-FieldMask"].split(",")))
        return httpx.Response(200, json={"places": []})

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        provider = GooglePlacesProvider("test-key", client=client)
        for required in ([], ["vegetarian"]):
            await provider.search(
                RecommendationRequest(
                    query="cafes",
                    entity_type="restaurant",
                    constraints=RecommendationConstraints(dietary_required=required),
                ),
                limit=3,
            )
    assert "places.servesVegetarianFood" not in fields[0]
    assert "places.servesVegetarianFood" in fields[1]
    assert all(
        "places.priceLevel" in mask and "places.editorialSummary" not in mask for mask in fields
    )
