from datetime import UTC, datetime
from io import BytesIO
from types import SimpleNamespace
from uuid import uuid4

import pytest
from PIL import Image

from vayca_agent.domain.enums import Channel
from vayca_agent.domain.messages import IncomingEnvelope
from vayca_agent.services import plan_conversation
from vayca_agent.services.plan_conversation import (
    _draft_summary_lines,
    _whatsapp_itinerary_photo,
    _whatsapp_trip_card_attachment,
    plan_intent,
    preference_prompt,
    recommendation_choices,
    recommendation_flow,
)


def test_photo_request_routes_to_the_existing_itinerary_flow():
    assert plan_intent("Give me photos of my itinerary") == "photos"


def test_whatsapp_draft_summary_keeps_timeline_in_the_private_editor():
    lines = _draft_summary_lines(
        {
            "planned_count": 4,
            "target_count": 5,
            "days": [
                {"date": "2026-10-08", "option_indices": [0]},
                {"date": "2026-10-09", "option_indices": [1]},
            ],
            "interest_summary": "food-first",
            "unfulfilled_must_see": [],
        },
        "Tokyo",
        ({"title": "Koffee Mameya"}, {"title": "Omotesando"}),
    )

    assert lines == [
        "*Day-by-day plan for Tokyo*",
        "4 of 5 new stops · 2 days",
        "Highlights: Koffee Mameya · Omotesando",
        "Your focus: food-first.",
        "Some slots remain open: not enough nearby places fit the available time and known hours.",
    ]
    assert "2026-10-08" not in "\n".join(lines)
    assert "option_indices" not in "\n".join(lines)


@pytest.mark.asyncio
async def test_plan_reply_starts_flexible_trip_without_flight_details(monkeypatch):
    tenant_id, user_id = uuid4(), uuid4()
    conversation = SimpleNamespace(owner_user_id=user_id, metadata_json={})

    class Repository:
        async def find_conversation_by_thread(self, *args, **kwargs):
            return conversation

    class UnitOfWork:
        repository = Repository()

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

    async def fake_queue_reply(coordinator, repo, envelope, reply, **kwargs):
        return reply

    monkeypatch.setattr(plan_conversation, "queue_reply", fake_queue_reply)
    envelope = IncomingEnvelope(
        tenant_id=tenant_id,
        user_id=user_id,
        channel=Channel.WHATSAPP,
        provider="whatsapp",
        external_message_id="flexible-trip-1",
        external_thread_id="flexible-thread",
        sender="15552031540",
        timestamp=datetime(2026, 9, 20, tzinfo=UTC),
        text="Plan a 5 day trip to Paris anytime in October",
    )

    reply = await plan_conversation.plan_reply(
        SimpleNamespace(_unit_of_work=lambda: UnitOfWork()), envelope
    )

    assert "flight" not in reply.casefold()
    assert "start and end dates" in reply
    assert conversation.metadata_json["pending_trip_creation"]["duration_days"] == 5


@pytest.mark.asyncio
async def test_whatsapp_itinerary_photo_upload_keeps_source_scope(tmp_path):
    from vayca_agent.providers.storage import LocalFilesystemStorage

    tenant_id, user_id, trip_id, attachment_id = (uuid4() for _ in range(4))
    storage_key = "private/itinerary/photo.jpg"
    storage = LocalFilesystemStorage(tmp_path)
    await storage.put(storage_key, b"JPEG", content_type="image/jpeg")
    uploaded = []

    class Repo:
        async def list_trip_items(self, tenant, trip):
            assert (tenant, trip) == (tenant_id, trip_id)
            return [
                SimpleNamespace(
                    metadata_json={
                        "source_attachment_id": str(attachment_id),
                        "source_attachment_content_type": "image/jpeg",
                    }
                )
            ]

    class Adapter:
        async def upload_media(self, content, *, filename, content_type):
            uploaded.append((content, filename, content_type))
            return "media-1"

    class Coordinator:
        provider_registry = SimpleNamespace(storage=storage)
        channel_registry = SimpleNamespace(get=lambda name: Adapter())

        async def owned_attachment(self, tenant, user, selected):
            assert (tenant, user, selected) == (tenant_id, user_id, attachment_id)
            return SimpleNamespace(filename="flight.jpg", storage_key=storage_key)

    attachment, available = await _whatsapp_itinerary_photo(
        Coordinator(),
        Repo(),
        SimpleNamespace(
            channel=Channel.WHATSAPP,
            tenant_id=tenant_id,
            user_id=user_id,
        ),
        trip_id,
    )

    assert available == 1
    assert attachment is not None and attachment.external_id == "media-1"
    assert uploaded == [(b"JPEG", "flight.jpg", "image/jpeg")]


@pytest.mark.asyncio
async def test_whatsapp_trip_card_upload_uses_owned_source_and_canonical_facts(tmp_path):
    from vayca_agent.providers.storage import LocalFilesystemStorage

    tenant_id, user_id, trip_id, attachment_id = (uuid4() for _ in range(4))
    storage_key = "private/itinerary/photo.jpg"
    storage = LocalFilesystemStorage(tmp_path)
    source = BytesIO()
    Image.new("RGB", (80, 40), "#d9c2a5").save(source, format="JPEG")
    await storage.put(storage_key, source.getvalue(), content_type="image/jpeg")
    uploaded = []

    class Repo:
        async def list_trip_items(self, tenant, trip):
            assert (tenant, trip) == (tenant_id, trip_id)
            return [
                SimpleNamespace(
                    metadata_json={
                        "source_attachment_id": str(attachment_id),
                        "source_attachment_content_type": "image/jpeg",
                    }
                )
            ]

        async def list_trip_travelers(self, tenant, trip):
            assert (tenant, trip) == (tenant_id, trip_id)
            return [SimpleNamespace(display_name="Neha"), SimpleNamespace(display_name="Maya")]

    class Adapter:
        async def upload_media(self, content, *, filename, content_type):
            uploaded.append((content, filename, content_type))
            return "trip-card-1"

    class Coordinator:
        provider_registry = SimpleNamespace(storage=storage)
        channel_registry = SimpleNamespace(get=lambda name: Adapter())

        async def owned_attachment(self, tenant, user, selected):
            assert (tenant, user, selected) == (tenant_id, user_id, attachment_id)
            return SimpleNamespace(filename="flight.jpg", storage_key=storage_key)

    attachment, available = await _whatsapp_trip_card_attachment(
        Coordinator(),
        Repo(),
        SimpleNamespace(channel=Channel.WHATSAPP, tenant_id=tenant_id, user_id=user_id),
        {
            "trip": {
                "id": str(trip_id),
                "destination": "Tokyo",
                "starts_on": "2026-10-08",
                "ends_on": "2026-10-15",
            },
            "items": [{"kind": "activity", "title": "Koffee Mameya", "status": "planned"}],
        },
    )

    assert available == 1
    assert attachment is not None
    assert attachment.external_id == "trip-card-1"
    assert attachment.filename == "vayca-trip-card.png"
    assert uploaded and uploaded[0][1:] == ("vayca-trip-card.png", "image/png")
    with Image.open(BytesIO(uploaded[0][0])) as image:
        assert image.size == (1080, 1350)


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


def test_configured_recommendation_flow_keeps_option_ids_scoped():
    flow = recommendation_flow(
        SimpleNamespace(recommendation_flow_id="123"),
        SimpleNamespace(channel=Channel.WHATSAPP),
        [{"title": "Cafe"}],
        "selection-token",
    )

    assert flow["id"] == "123"
    assert flow["data"]["form"] == "vayca_recommendations_v1"
    assert flow["data"]["options"][0]["id"] == "vayca:recommendation:selection-token:0"
