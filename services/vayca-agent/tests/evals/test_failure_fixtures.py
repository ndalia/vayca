from evals.failure_fixtures import load_failure_fixtures


def test_circular_flight_failure_fixture_is_bounded_and_replayable():
    cases = load_failure_fixtures()

    assert len(cases) == 1
    case = cases[0]
    assert case.case_id == "traveler.circular-flight-destination"
    assert case.initial_state["flight"]["departure_airport"] == "PHL"
    assert case.initial_state["flight"]["arrival_airport"] == "ORD"
    assert case.turns[0]["expect"]["response_contains"] == ["Chicago"]
