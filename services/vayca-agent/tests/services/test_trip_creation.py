from datetime import date

from vayca_agent.services.plan_conversation import (
    next_trip_preference,
    plan_intent,
    plan_request,
    preference_answer,
)
from vayca_agent.services.trip_creation import (
    date_question,
    is_trip_creation_request,
    parse_trip_request,
    trip_creation_question,
)
from vayca_agent.services.trip_intake import destination_timezone, trip_query_clues


def test_existing_trip_planning_is_not_new_trip_creation():
    from vayca_agent.recommendation import is_broad_sightseeing_request

    for query in (
        "plan my trip",
        "Can you plan my whole 7-day Paris trip?",
        "help me plan our trip",
        "organize this trip",
        "map out my Paris itinerary",
    ):
        assert plan_intent(query) == "recommend", query
        assert is_broad_sightseeing_request(query), query
        assert not is_trip_creation_request(query), query
    assert plan_intent("Plan my new trip to Paris") == "create"
    assert plan_intent("What's the weather for my trip?") is None
    assert plan_intent("Show my itinerary") == "view"


def test_create_trip_request_parses_destination_dates_and_timezone() -> None:
    request = parse_trip_request(
        "I want to plan a trip to Paris October 10-15, 2026",
        reference_date=date(2026, 9, 7),
    )

    assert request is not None
    assert request.destination == "Paris"
    assert request.starts_on == date(2026, 10, 10)
    assert request.ends_on == date(2026, 10, 15)
    assert request.timezone == "Europe/Paris"
    assert plan_intent("I want to plan a trip to Paris in October") == "create"
    assert plan_request("I want to plan a trip to Paris in October")
    assert is_trip_creation_request("Book a trip to Paris in October")
    assert plan_intent("Book a trip to Paris in October") == "create"
    assert is_trip_creation_request("I'm planning for a trip to Paris in October")
    assert plan_intent("I'm planning a trip to Paris in October") == "create"
    assert plan_intent("What restaurants are good for my trip to Paris?") == "recommend"
    assert plan_intent("Ask for more recs for the Paris trip") == "recommend"

    natural_duration = parse_trip_request(
        "I want to plan a trip to Mumbai for two weeks",
        reference_date=date(2026, 9, 7),
    )
    assert natural_duration is not None
    assert natural_duration.destination == "Mumbai"

    explicit_duration = parse_trip_request(
        "Plan my trip to Greece for 7 days",
        reference_date=date(2026, 9, 7),
    )
    assert explicit_duration is not None
    assert explicit_duration.destination == "Greece"
    assert explicit_duration.duration_days == 7

    new_plan = parse_trip_request(
        "Create a new plan for Greece",
        reference_date=date(2026, 9, 7),
    )
    assert new_plan is not None and new_plan.destination == "Greece"
    assert plan_intent("Create a new plan for Greece") == "create"


def test_destination_first_creation_parses_amsterdam() -> None:
    request = parse_trip_request(
        "Create a new Amsterdam trip October 10-15, 2026",
        reference_date=date(2026, 9, 7),
    )

    assert request is not None
    assert request.destination == "Amsterdam"
    assert request.starts_on == date(2026, 10, 10)
    assert request.ends_on == date(2026, 10, 15)
    assert request.timezone == "Europe/Amsterdam"
    assert plan_intent("Create a new Amsterdam trip") == "create"


def test_month_only_creation_asks_for_dates_without_inventing_them() -> None:
    request = parse_trip_request(
        "I want to plan a trip to Paris in October",
        reference_date=date(2026, 9, 7),
    )

    assert request is not None and request.needs_dates
    assert "October 2026" in date_question(request)
    assert "Paris sounds good" in trip_creation_question(request)
    completed = parse_trip_request(
        "October 10-15",
        reference_date=date(2026, 9, 7),
        pending={"destination": "Paris", "month": 10, "year": 2026},
    )
    assert completed is not None
    assert (completed.starts_on, completed.ends_on) == (date(2026, 10, 10), date(2026, 10, 15))


def test_destination_planning_collects_duration_before_start_date() -> None:
    request = parse_trip_request(
        "Plan my trip to Greece",
        reference_date=date(2026, 9, 7),
    )

    assert request is not None and request.destination == "Greece"
    assert request.timezone == "Europe/Athens"
    assert "how many days" in trip_creation_question(request).casefold()

    duration = parse_trip_request(
        "7 days",
        reference_date=date(2026, 9, 7),
        pending={"destination": "Greece"},
    )
    assert duration is not None and duration.duration_days == 7 and duration.needs_dates
    start = parse_trip_request(
        "October 1",
        reference_date=date(2026, 9, 7),
        pending={"destination": "Greece", "duration_days": 7},
    )
    assert start is not None
    assert (start.starts_on, start.ends_on) == (date(2026, 10, 1), date(2026, 10, 7))


def test_pending_creation_collects_destination_before_dates() -> None:
    request = parse_trip_request(
        "I want to plan a trip",
        reference_date=date(2026, 9, 7),
    )

    assert request is not None and not request.destination
    assert "city or region" in trip_creation_question(request)
    destination = parse_trip_request(
        "Paris",
        reference_date=date(2026, 9, 7),
        pending={"awaiting": "destination"},
    )
    assert destination is not None
    assert destination.destination == "Paris"
    assert destination.needs_dates
    assert "What start and end dates" in trip_creation_question(destination)
    natural = parse_trip_request(
        "I want to go to Mumbai as the destination",
        reference_date=date(2026, 9, 7),
        pending={"awaiting": "destination"},
    )
    assert natural is not None and natural.destination == "Mumbai"


def test_named_plan_query_is_view_intent() -> None:
    assert plan_intent("What is my Paris plan") == "view"


def test_destination_matching_covers_created_trips_and_flight_trips() -> None:
    clues = trip_query_clues("Find restaurants in Paris")

    assert any(kind == "destination" and "paris" in values for kind, values in clues)
    assert destination_timezone("Paris") == "Europe/Paris"


def test_trip_preference_questions_are_incremental() -> None:
    first = next_trip_preference([])
    second = next_trip_preference([first["key"]])

    assert first["key"] == "travel_style"
    assert second["key"] == "activity_style"
    assert preference_answer(first, "1") == first["options"][0]
    assert preference_answer(first, "something slower") == "something slower"
    assert next_trip_preference(["travel_style", "activity_style", "budget_style"]) is None
