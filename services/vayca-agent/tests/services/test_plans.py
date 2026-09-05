from types import SimpleNamespace as NS

import pytest
from pydantic import ValidationError

from vayca_agent.services.plans import PlanInput
from vayca_agent.services.recommendations import Option, Options, verified_options


def test_itinerary_timezone_labels_follow_the_event_date():
    from datetime import UTC, datetime
    from uuid import uuid4

    from vayca_agent.domain.enums import TripItemKind
    from vayca_agent.services.plans import item_view

    row = NS(
        id=uuid4(),
        title="Flight",
        kind=TripItemKind.FLIGHT,
        location="",
        metadata_json={"arrival_airport": "DEL"},
        timezone="America/Denver",
        starts_at=datetime(2026, 7, 10, 12, tzinfo=UTC),
        ends_at=datetime(2026, 7, 11, 12, tzinfo=UTC),
        updated_at=datetime.now(UTC),
    )
    view = item_view(row, "UTC")
    assert view["timezone_label"] == "MDT"
    assert view["arrival_timezone_label"] == "IST"
    assert view["timezone"] == "America/Denver"
    row.starts_at = datetime(2026, 1, 10, 12, tzinfo=UTC)
    assert item_view(row, "UTC")["timezone_label"] == "MST"
    row.timezone = "America/Los_Angeles"
    assert item_view(row, "UTC")["timezone_label"] == "PST"
    row.starts_at = datetime(2026, 7, 10, 12, tzinfo=UTC)
    assert item_view(row, "UTC")["timezone_label"] == "PDT"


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
