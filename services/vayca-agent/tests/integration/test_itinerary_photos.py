"""Private itinerary photos stay bound to the owner and source attachment."""

from datetime import UTC, date, datetime
from uuid import uuid4

import httpx
import pytest
from tests.integration.test_postgres_persistence import engine, pytestmark  # noqa: F401

from vayca_agent.config import Settings
from vayca_agent.db.repositories import Repository
from vayca_agent.db.session import create_session_factory
from vayca_agent.domain.enums import Channel, TripItemKind
from vayca_agent.domain.messages import IncomingEnvelope, MessageAttachment
from vayca_agent.main import create_app
from vayca_agent.providers.registry import build_provider_registry
from vayca_agent.services.coordinator import ApplicationCoordinator
from vayca_agent.services.reservation_extractor import ReservationExtraction
from vayca_agent.services.social import create_access_session, create_share


def auth(token):
    return {"Authorization": "Bearer " + token}


@pytest.mark.asyncio
async def test_owner_itinerary_can_fetch_source_photo_but_shared_view_cannot(  # noqa: F811
    engine,  # noqa: F811
    tmp_path,
):
    factory = create_session_factory(engine)
    async with factory() as session:
        repo = Repository(session)
        tenant = await repo.create_tenant("itinerary-photo", "Itinerary photo")
        owner = await repo.create_user(tenant.id, display_name="Owner")
        trip = await repo.create_trip(
            tenant.id,
            owner_user_id=owner.id,
            name="Paris",
            destination="Paris",
            starts_on=date(2026, 10, 1),
            ends_on=date(2026, 10, 3),
        )
        owner_session = await create_access_session(
            repo, tenant.id, owner.id, trip.id, mode="edit", expires_in=None
        )
        await session.commit()

    settings = Settings(app_env="test", local_storage_path=str(tmp_path))
    providers = build_provider_registry(settings, storage_root=str(tmp_path))
    coordinator = ApplicationCoordinator(factory, provider_registry=providers)
    attachment_id = uuid4()
    envelope = IncomingEnvelope(
        tenant_id=tenant.id,
        user_id=owner.id,
        channel=Channel.WHATSAPP,
        provider="whatsapp",
        sender="15555550123",
        external_message_id="photo-flight",
        external_thread_id="photo-thread",
        timestamp=datetime.now(UTC),
        text="Here is my booking",
    )
    storage_key = f"{tenant.id}/messages/{envelope.envelope_id}/0-flight.jpg"
    attachment = MessageAttachment(
        attachment_id=attachment_id,
        filename="flight.jpg",
        content_type="image/jpeg",
        storage_key=storage_key,
        size_bytes=4,
    )
    envelope = envelope.model_copy(update={"attachments": [attachment]})
    message, inserted = await coordinator.persist_message(envelope, thread_id="photo-thread")
    assert inserted is True
    await providers.storage.put(storage_key, b"JPEG", content_type="image/jpeg")
    result = await coordinator.record_attachment_extraction(
        envelope,
        message.id,
        0,
        attachment,
        ReservationExtraction(
            kind=TripItemKind.FLIGHT,
            title="AF 123",
            external_id="AF123",
            departure_airport="SFO",
            arrival_airport="CDG",
            departure_date=date(2026, 10, 1),
            starts_at=datetime(2026, 10, 1, 16, tzinfo=UTC),
            ends_at=datetime(2026, 10, 2, 4, tzinfo=UTC),
        ),
        selected_trip_id=trip.id,
    )
    assert result["trip_item_id"] is not None

    async with factory() as session:
        share = await create_share(
            Repository(session),
            tenant.id,
            owner.id,
            trip.id,
            permissions={
                "view": True,
                "save": False,
                "copy": False,
                "edit": False,
                "join": False,
                "manage": False,
            },
            expires_in=None,
        )
        await session.commit()

    app = create_app(settings=settings, coordinator=coordinator)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="https://test"
    ) as client:
        owner_view = await client.get("/itinerary/api", headers=auth(owner_session["token"]))
        assert owner_view.status_code == 200, owner_view.text
        item = owner_view.json()["items"][0]
        assert item["photo_available"] is True
        photo = await client.get(
            f"/itinerary/api/items/{item['id']}/photo",
            headers=auth(owner_session["token"]),
        )
        assert photo.status_code == 200, photo.text
        assert photo.headers["content-type"] == "image/jpeg"
        assert photo.content == b"JPEG"

        shared_headers = auth("share:" + share["token"])
        shared_view = await client.get("/itinerary/api", headers=shared_headers)
        assert shared_view.status_code == 200, shared_view.text
        assert "photo_available" not in shared_view.json()["items"][0]
        assert (
            await client.get(f"/itinerary/api/items/{item['id']}/photo", headers=shared_headers)
        ).status_code == 404
