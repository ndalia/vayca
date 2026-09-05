from types import SimpleNamespace as NS

import pytest
from pydantic import ValidationError

from vayca_agent.services.plans import PlanInput
from vayca_agent.services.recommendations import Option, Options, verified_options


def test_plan_clocks_and_verified_sources():
    from vayca_agent.services.plan_conversation import proposal_text
    from vayca_agent.services.trip_intake import trip_query_clues

    preview = proposal_text(
        {
            "item_id": None,
            "plan": PlanInput(
                title="Dinner",
                timezone="America/Los_Angeles",
                duration_minutes=90,
                note="Outdoor table",
            ).model_dump(mode="json"),
        }
    )
    assert "90 minutes" in preview and "Outdoor table" in preview
    assert trip_query_clues("Dinner at Spinasse at 7 pm") == []
    base = {"title": "Dinner", "timezone": "America/Los_Angeles"}
    for clock in ("2026-03-08T02:30", "2026-11-01T01:30", "2026-09-10T19:00Z"):
        with pytest.raises(ValidationError):
            PlanInput(**base, starts_local=clock)
    assert PlanInput(**base, starts_local="2026-09-10T19:00").starts_local.hour == 19
    with pytest.raises(ValidationError):
        PlanInput(title=" ", timezone="UTC")
    with pytest.raises(ValidationError):
        PlanInput(title="Dinner", timezone="Not/AZone")
    option = Option(
        title="Museum",
        kind="activity",
        location="Seattle",
        reason="A relaxed visit",
        source_url="https://example.com/museum",
        source_title="Official museum",
    )
    response = NS(output_parsed=Options(options=[option]), output=[])
    assert verified_options(response) == []
    response.output = [
        NS(
            type="message",
            content=[NS(annotations=[NS(type="url_citation", url=option.source_url)])],
        )
    ]
    assert len(verified_options(response)) == 1
    response.output[0].content[0].annotations[0].url += "?utm_source=openai"
    assert len(verified_options(response)) == 1
    response.output = [
        NS(
            type="web_search_call",
            action=NS(sources=[{"type": "url", "url": option.source_url + "?utm_source=openai"}]),
        )
    ]
    assert len(verified_options(response)) == 1
    option.source_url = "https://127.0.0.1/private"
    assert verified_options(response) == []
