from vayca_agent.services.plan_conversation import preference_prompt


def test_configured_flow_prompt_does_not_duplicate_tap_options_as_numbered_text():
    message = preference_prompt(
        {
            "text": "How should I spend the day?",
            "options": ("Food", "Museums"),
            "flow_token": "scoped-token",
        }
    )

    assert "Tap an option below" in message
    assert "1. Food" not in message
