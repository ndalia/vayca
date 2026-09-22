from types import SimpleNamespace as NS

import pytest
from pydantic import ValidationError

from vayca_agent.services.plans import PlanInput
from vayca_agent.services.recommendations import Option, Options, verified_options


def test_conversational_plan_routes_and_private_button():
    from uuid import uuid4

    from vayca_agent.services.plan_conversation import itinerary_button, plan_intent, plan_request

    for query in (
        "Fast, what's my plan?",
        "Can I see my itinerary?",
        "Send me my Seattle plan",
        "What are our plans?",
        "What's next?",
        "What am I doing tomorrow?",
        "What is my itinerary?",
    ):
        assert plan_intent(query) == "view", query
    for query in (
        "What should we do there?",
        "Recommend things to do",
        "Any ideas for Seattle?",
        "Where should we eat in Seattle?",
        "Find me a restaurant",
        "Book a table for two",
        "Could you give me a few ideas for Paris?",
        "Can you find something fun near the hotel?",
        "What's worth checking out?",
        "Any good spots for dinner?",
        "What are the main famous attractions in Paris?",
        "Give me a whole itinerary for Paris",
        "Build a 10-day itinerary for Paris",
        "Make me an itinerary for Paris",
    ):
        assert plan_intent(query) == "recommend", query
    for query in (
        "I'm tired. Make this afternoon easier, but keep dinner.",
        "Make this cheaper but keep the hotel.",
    ):
        assert plan_intent(query) == "replan", query
    for query in (
        "Move it back an hour",
        "Cancel lunch",
        "Add the second option",
        "Dinner Friday at Spinasse at 7 pm",
    ):
        assert plan_intent(query) == "edit" and plan_request(query)
    for query in (
        "What's the weather?",
        "What time is my flight?",
        "What do you remember about me?",
    ):
        assert not plan_request(query)
    url = f"https://example.com/itinerary?trip={uuid4()}#{uuid4()}." + "x" * 43
    body, cta = itinerary_button(f"Your plan\n{url}\nPrivate", "https://example.com")
    assert "https" not in body and cta == {"url": url, "display_text": "Open trip"}
    assert itinerary_button(url, "https://other.example")[1] is None
    assert (
        itinerary_button("https://example.com/itinerary?trip=unsafe", "https://example.com")[1]
        is None
    )


def test_shared_itinerary_message_defaults_to_view_and_accepts_explicit_editing():
    from vayca_agent.services.plan_conversation import _share_request, _shared_query

    assert _share_request("Share my Paris itinerary with VK.") == ("Paris", "VK", "view")
    assert _share_request("Share my Paris itinerary with VK for editing.") == (
        "Paris",
        "VK",
        "edit",
    )
    assert _shared_query("Show me trips shared with me") == ("list", None)
    assert _shared_query("Show me the trip Neha shared") == ("named", "Neha")


def test_booking_links_require_independent_public_source_evidence():
    option = Option(
        title="Cafe",
        kind="dining",
        location="Seattle",
        reason="Italian food",
        source_url="https://example.com/cafe",
        source_title="Cafe",
        reservation_url="https://www.opentable.com/r/example-cafe-seattle",
    )
    sources = [{"url": option.source_url}]
    response = NS(
        output_parsed=Options(options=[option]),
        output=[NS(type="web_search_call", action=NS(sources=sources))],
    )
    assert verified_options(response)[0]["reservation_url"] is None
    sources.append({"url": option.reservation_url})
    assert verified_options(response)[0]["reservation_url"] == option.reservation_url
    sources.pop(0)
    assert verified_options(response)[0]["source_url"] == option.reservation_url
    assert verified_options(response)[0]["source_title"] == "Reservation page"
    sources.append({"url": option.source_url})
    for unsafe in (
        "https://127.0.0.1/book",
        "https://user:password@example.com/book",
        "http://example.com/book",
        "javascript:alert(1)",
        "https://example.com/\nbook",
    ):
        option.reservation_url = unsafe
        sources.append({"url": unsafe})
        assert verified_options(response)[0]["reservation_url"] is None
    option.reservation_url = option.source_url
    option.kind = "activity"
    assert verified_options(response)[0]["reservation_url"] is None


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
    assert view["photo_available"] is False
    row.starts_at = datetime(2026, 1, 10, 12, tzinfo=UTC)
    assert item_view(row, "UTC")["timezone_label"] == "MST"
    row.timezone = "America/Los_Angeles"
    assert item_view(row, "UTC")["timezone_label"] == "PST"
    row.starts_at = datetime(2026, 7, 10, 12, tzinfo=UTC)
    assert item_view(row, "UTC")["timezone_label"] == "PDT"


def test_itinerary_item_photo_flag_only_advertises_a_linked_source_attachment():
    from datetime import UTC, datetime
    from uuid import uuid4

    from vayca_agent.domain.enums import TripItemKind
    from vayca_agent.services.plans import item_view

    row = NS(
        id=uuid4(),
        title="Imported flight",
        kind=TripItemKind.FLIGHT,
        location="SFO",
        metadata_json={
            "source_attachment_id": str(uuid4()),
            "source_attachment_content_type": "image/jpeg",
        },
        timezone="UTC",
        starts_at=datetime(2026, 10, 1, 12, tzinfo=UTC),
        ends_at=None,
        updated_at=datetime.now(UTC),
    )

    assert item_view(row, "UTC")["photo_available"] is True


def test_itinerary_revision_includes_trip_and_item_updates():
    from datetime import UTC, datetime

    from vayca_agent.services.plans import itinerary_revision

    trip = NS(updated_at=datetime(2026, 10, 1, 12, tzinfo=UTC))
    item = NS(updated_at=datetime(2026, 10, 1, 11, tzinfo=UTC))

    assert itinerary_revision([item], trip) == trip.updated_at
    trip.updated_at = datetime(2026, 10, 1, 13, tzinfo=UTC)
    assert itinerary_revision([item], trip) == trip.updated_at


def test_itinerary_items_preserve_map_coordinates_for_saved_places():
    from datetime import UTC, datetime
    from uuid import uuid4

    from vayca_agent.domain.enums import TripItemKind
    from vayca_agent.services.plans import item_view

    row = NS(
        id=uuid4(),
        title="Museum",
        kind=TripItemKind.ACTIVITY,
        location="See Google Maps",
        metadata_json={
            "place_id": "ChIJmuseum123",
            "latitude": 48.8584,
            "longitude": 2.2945,
            "plan_travel_minutes": 18,
            "plan_travel_mode": "walking",
            "plan_travel_source": "estimated_walking",
            "plan_status": "planned",
        },
        timezone="Europe/Paris",
        starts_at=datetime(2026, 10, 1, 9, tzinfo=UTC),
        ends_at=None,
        updated_at=datetime.now(UTC),
    )
    view = item_view(row, "UTC")
    assert view["place_id"] == "ChIJmuseum123"
    assert view["latitude"] == 48.8584
    assert view["longitude"] == 2.2945
    assert view["travel_minutes"] == 18
    assert view["travel_mode"] == "walking"
    assert view["travel_source"] == "estimated_walking"


def test_duplicate_review_keeps_protected_records_and_only_offers_editable_copies():
    from datetime import UTC, datetime, timedelta
    from uuid import uuid4

    from vayca_agent.domain.enums import TripItemKind
    from vayca_agent.services.plans import duplicate_review

    start = datetime(2026, 10, 1, 10, tzinfo=UTC)

    def row(*, status, managed, minutes, created_offset):
        return NS(
            id=uuid4(),
            title="Rijksmuseum",
            kind=TripItemKind.ACTIVITY,
            location="Museumplein 1",
            metadata_json={"plan_status": status, "plan_managed": managed},
            timezone="Europe/Amsterdam",
            starts_at=start,
            ends_at=start + timedelta(minutes=minutes),
            created_at=start + timedelta(seconds=created_offset),
            updated_at=start,
        )

    protected = row(status="booked", managed=False, minutes=60, created_offset=1)
    duplicate = row(status="planned", managed=True, minutes=60, created_offset=2)
    review = duplicate_review([protected, duplicate], "Europe/Amsterdam")

    assert len(review) == 1
    assert review[0]["keep"]["id"] == str(protected.id)
    assert [item["id"] for item in review[0]["duplicates"]] == [str(duplicate.id)]
    assert review[0]["protected"] == []


def test_recalculate_ordered_rows_compacts_saved_stops_and_refreshes_coordinate_estimates():
    from datetime import UTC, datetime, timedelta
    from uuid import uuid4

    from vayca_agent.domain.enums import TripItemKind
    from vayca_agent.services.plans import _recalculate_ordered_rows

    first = NS(
        id=uuid4(),
        kind=TripItemKind.ACTIVITY,
        starts_at=datetime(2026, 10, 1, 9, tzinfo=UTC),
        ends_at=datetime(2026, 10, 1, 10, tzinfo=UTC),
        timezone="UTC",
        metadata_json={
            "plan_managed": True,
            "plan_status": "planned",
            "latitude": 48.85,
            "longitude": 2.29,
        },
    )
    second = NS(
        id=uuid4(),
        kind=TripItemKind.ACTIVITY,
        starts_at=datetime(2026, 10, 1, 15, tzinfo=UTC),
        ends_at=datetime(2026, 10, 1, 16, tzinfo=UTC),
        timezone="UTC",
        metadata_json={
            "plan_managed": True,
            "plan_status": "planned",
            "latitude": 48.86,
            "longitude": 2.30,
            "plan_travel_mode": "walking",
        },
    )

    changed = _recalculate_ordered_rows([first, second], "2026-10-01", "UTC")

    assert second.starts_at == first.ends_at + timedelta(
        minutes=second.metadata_json["plan_travel_minutes"]
    )
    assert second.starts_at < datetime(2026, 10, 1, 15, tzinfo=UTC)
    assert second.metadata_json["plan_travel_source"] == "estimated_walking"
    assert second in changed


def test_plan_coordinates_must_be_a_complete_pair():
    with pytest.raises(ValidationError):
        PlanInput(title="Museum", timezone="Europe/Paris", latitude=48.8584)


def test_plan_confirmation_and_agenda_use_short_date_aware_timezones():
    from vayca_agent.services.plan_conversation import agenda_text, proposal_text

    for zone, clock, label in (
        ("America/Los_Angeles", "2026-09-11T13:00", "PDT"),
        ("America/Los_Angeles", "2026-01-11T13:00", "PST"),
        ("America/Chicago", "2026-09-11T13:00", "CDT"),
        ("America/Chicago", "2026-01-11T13:00", "CST"),
        ("America/Denver", "2026-09-11T13:00", "MDT"),
        ("Asia/Kolkata", "2026-09-11T13:00", "IST"),
        ("America/Los_Angeles", None, "Unscheduled"),
    ):
        plan = PlanInput(title="Lunch", timezone=zone, starts_local=clock).model_dump(mode="json")
        for reply in (
            proposal_text({"item_id": None, "plan": plan}),
            agenda_text({"trip": {"name": "Trip"}, "items": [plan], "warnings": []}),
        ):
            assert label in reply
            assert zone not in reply
        assert plan["timezone"] == zone  # Display formatting never changes canonical timezone.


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
