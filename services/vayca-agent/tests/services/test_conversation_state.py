from vayca_agent.services.conversation_state import decide_turn


def test_explicit_new_trip_supersedes_stale_assignment():
    decision = decide_turn(
        "Plan a new trip to Amsterdam",
        {
            "pending_trip_assignment": {"flight": "DL0681"},
            "pending_trip_creation": {"awaiting": "dates"},
        },
    )

    assert decision.route == "new_trip"
    assert decision.superseded is True
    assert "explicit_new_trip" in decision.reason_codes


def test_date_answer_binds_to_active_creation_flow():
    decision = decide_turn(
        "Oct 10 - 15",
        {"pending_trip_creation": {"awaiting": "dates"}},
    )

    assert decision.route == "trip_creation_answer"
    assert decision.pending_question == "dates"


def test_flight_confirmation_wins_over_stale_trip_creation_flow():
    decision = decide_turn(
        "Confirm",
        {
            "pending_trip_assignment": {"flight": "AA1739"},
            "pending_trip_creation": {"destination": "Chicago", "awaiting": "dates"},
        },
    )

    assert decision.route == "flight_assignment"
    assert decision.reason_codes == ("pending_flight_assignment",)


def test_ignore_flight_is_a_stop_route_before_other_flows():
    decision = decide_turn(
        "ignore this flight",
        {"pending_trip_creation": {"awaiting": "dates"}},
    )

    assert decision.route == "stop"
    assert decision.reason_codes == ("security_or_stop_command",)


def test_trip_button_selection_is_not_routed_to_planning():
    trip_id = "12345678-1234-5678-1234-567812345678"

    decision = decide_turn("show my trip", {"interactive_reply_id": f"vayca:trip:{trip_id}"})

    assert decision.route == "trip_selection"
    assert decision.selected_trip_id == trip_id
