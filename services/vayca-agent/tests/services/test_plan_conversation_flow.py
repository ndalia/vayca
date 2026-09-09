from vayca_agent.services.plan_conversation import preference_prompt, recommendation_choices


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


def test_recommendations_render_as_tap_choices_with_scoped_ids():
    choices = recommendation_choices(
        [{"title": "A very long restaurant name that needs truncation"}, {"title": "Museum"}],
        "selection-token",
    )

    assert choices == [
        {
            "id": "vayca:recommendation:selection-token:0",
            "title": "A very long restaur…",
        },
        {"id": "vayca:recommendation:selection-token:1", "title": "Museum"},
    ]
