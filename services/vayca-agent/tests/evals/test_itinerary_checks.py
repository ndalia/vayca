from datetime import UTC, datetime

from evals.itinerary_checks import TravelConstraints, evaluate_itinerary

from vayca_agent.places.constraints import CostEstimate, Visit, normalize_hours


def visit(**updates):
    values = dict(
        place_id="dinner",
        category="dining",
        arrival_at=datetime(2030, 4, 15, 19, tzinfo=UTC),
        duration_minutes=60,
        cost=CostEstimate(known=True, expected_cost=10, high_cost=10, currency="USD"),
        hours=normalize_hours({"regular": {1: [{"open_minute": 0, "close_minute": 1440}]}}),
        metadata={"walking_minutes": 5, "verified_dietary_attributes": ["vegetarian"]},
    )
    values.update(updates)
    return Visit(**values)


def test_feasible_sourced_visit_and_hard_failures_cannot_be_hidden():
    constraints = TravelConstraints(max_walking_minutes=15, dietary_requirements=["vegetarian"])
    assert evaluate_itinerary([visit()], constraints)["hard_constraint_pass"]
    bad = visit(metadata={"walking_minutes": 35, "verified_dietary_attributes": []})
    result = evaluate_itinerary([bad], constraints)
    assert result["score"] == 0
    assert {item["code"] for item in result["violations"]} == {
        "WALKING_LIMIT",
        "DIETARY_CONSTRAINT",
    }
    unknown = evaluate_itinerary([visit(hours=None, cost=None, metadata={})], constraints)
    assert {item["code"] for item in unknown["violations"]} >= {
        "UNKNOWN_HOURS",
        "UNKNOWN_PRICE",
        "UNKNOWN_WALKING",
        "UNKNOWN_DIETARY_ATTRIBUTES",
    }
    overlap = evaluate_itinerary(
        [visit(), visit(place_id="second", travel_minutes=30)], constraints
    )
    assert "TRAVEL_TIME_CONFLICT" in {item["code"] for item in overlap["violations"]}
    excluded = evaluate_itinerary([visit()], TravelConstraints(excluded_place_ids=["dinner"]))
    assert not excluded["hard_constraint_pass"]
