"""Preserved links keep scope and permissions through the real browser API."""

import hashlib
import importlib
import json
from datetime import UTC, date, datetime, timedelta
from uuid import uuid4

import httpx
import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import text
from tests.integration.test_postgres_persistence import engine, pytestmark  # noqa: F401

from vayca_agent.config import Settings
from vayca_agent.db.repositories import Repository, TenantScopeError
from vayca_agent.db.session import create_session_factory
from vayca_agent.domain.enums import Channel, TripItemKind
from vayca_agent.domain.messages import IncomingEnvelope
from vayca_agent.main import create_app
from vayca_agent.services.coordinator import ApplicationCoordinator
from vayca_agent.services.plan_conversation import itinerary_button
from vayca_agent.services.runtime import Runtime
from vayca_agent.services.social import (
    ShareUnavailable,
    claim_share,
    create_access_session,
    resolve_access_session,
)


def auth(token):
    return {"Authorization": "Bearer " + token}


@pytest.mark.asyncio
async def test_preserved_group_sharing_permissions_and_revocation(engine, monkeypatch):  # noqa: F811
    def migrate(connection):
        for table in ("share_grants", "trip_access_sessions"):
            connection.execute(text(f"ALTER TABLE {table} ALTER COLUMN expires_at SET NOT NULL"))
        migration = importlib.import_module("migrations.versions.0028_preserved_itinerary_links")
        with Operations.context(MigrationContext.configure(connection)):
            migration.upgrade()

    async with engine.begin() as connection:
        await connection.run_sync(migrate)
    factory = create_session_factory(engine)
    async with factory() as session:
        repo = Repository(session)
        tenant = await repo.create_tenant("preserved-links", "Preserved links")
        owner = await repo.create_user(tenant.id, display_name="Owner")
        people = [await repo.create_user(tenant.id, display_name=f"Friend {i}") for i in range(3)]
        identities = [
            await repo.create_channel_identity(
                tenant.id,
                provider="whatsapp",
                channel=Channel.WHATSAPP,
                external_identity=f"+1555000000{i}",
                user_id=person.id,
                display_name=person.display_name,
            )
            for i, person in enumerate(people)
        ]
        trip = await repo.create_trip(
            tenant.id,
            owner_user_id=owner.id,
            name="Paris and London",
            destination="Paris",
            starts_on=date(2026, 10, 1),
            ends_on=date(2026, 10, 8),
            member_user_ids=[people[2].id],
        )
        shared_stop = await repo.create_trip_item(
            tenant.id,
            trip_id=trip.id,
            kind=TripItemKind.DINING,
            title="Dinner at Le Jules Verne",
            starts_at=datetime(2026, 10, 2, 17, tzinfo=UTC),
            timezone="Europe/Paris",
            location="Champ de Mars, Paris",
            metadata={
                "plan_status": "planned",
                "plan_managed": True,
                "plan_note": "Secret birthday surprise",
                "plan_provenance": {"source_message_id": "private-message-id"},
                "place_id": "private-place-id",
                "latitude": 48.8584,
                "longitude": 2.2945,
            },
        )
        owner_session = await create_access_session(
            repo, tenant.id, owner.id, trip.id, mode="edit", expires_in=None
        )
        owner_token = owner_session["token"]
        legacy_secret = "a" * 43
        conversation = await repo.create_conversation(
            tenant.id,
            owner_user_id=owner.id,
            metadata={
                "itinerary_grant": {
                    "hash": hashlib.sha256(legacy_secret.encode()).hexdigest(),
                    "trip_id": str(trip.id),
                    "expires_at": (datetime.now(UTC) + timedelta(hours=2)).isoformat(),
                },
                "recommendation_options": {
                    "trip_id": str(trip.id),
                    "expires_at": (datetime.now(UTC) + timedelta(hours=2)).isoformat(),
                    "options": [{"title": "Owner-only draft"}],
                },
                "replan_proposal": {"status": "proposed", "title": "Owner-only replan"},
                "last_replan_change": {"summary": "Owner-only change"},
            },
        )
        legacy_token = f"{conversation.id}.{legacy_secret}"
        await session.commit()
    coordinator = ApplicationCoordinator(factory, itinerary_base_url="https://test")
    app = create_app(settings=Settings(app_env="test"), coordinator=coordinator)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="https://test"
    ) as client:
        headers = auth(owner_token)
        recipients = await client.get("/itinerary/api/share-recipients", headers=headers)
        assert recipients.status_code == 200
        assert {row["user_id"] for row in recipients.json()["recipients"]} == {
            str(person.id) for person in people
        }
        upgraded = await client.post("/itinerary/api/preserve", headers=auth(legacy_token), json={})
        assert upgraded.status_code == 200, upgraded.text
        upgraded_token = upgraded.json()["url"].split("#")[1]
        assert upgraded_token != legacy_token
        assert (await client.get("/itinerary/api", headers=headers)).json()["trip"]["can_share"]
        invalid = await client.post(
            "/itinerary/api/share", headers=headers, json={"access_mode": "edit"}
        )
        assert invalid.status_code == 422
        public = (await client.post("/itinerary/api/share", headers=headers, json={})).json()
        assert public["expires_at"] is None
        public_headers = auth("share:" + public["share_url"].split("#share:")[1])
        assert "?trip=shared#share:" in public["share_url"]
        public_view = await client.get("/itinerary/api", headers=public_headers)
        assert public_view.status_code == 200
        public_data = public_view.json()
        assert public_data["trip"]["id"] == "shared"
        public_item = public_data["items"][0]
        assert public_item["id"] == "shared-stop-1"
        assert str(shared_stop.id) not in json.dumps(public_data)
        assert not {
            "note",
            "provenance",
            "place_id",
            "latitude",
            "longitude",
            "revision",
        }.intersection(public_item)
        assert "Secret birthday surprise" not in json.dumps(public_data)
        assert "private-message-id" not in json.dumps(public_data)
        group = (
            await client.post(
                "/itinerary/api/share",
                headers=headers,
                json={"audience": "group", "access_mode": "edit"},
            )
        ).json()
        group_token = group["share_url"].split("#invite:")[1]
        assert group["expires_at"] is None
        preview = await client.get(
            "/itinerary/api/invitation", headers=auth("invite:" + group_token)
        )
        assert preview.json()["max_claims"] == 100 and preview.json()["access_mode"] == "edit"
        # Changing the fragment type cannot bypass recipient authentication.
        assert (
            await client.get("/itinerary/api", headers=auth("share:" + group_token))
        ).status_code == 401
        single = (
            await client.post(
                "/itinerary/api/share",
                headers=headers,
                json={
                    "audience": "person",
                    "recipient_user_id": str(people[2].id),
                    "access_mode": "view",
                },
            )
        ).json()
        single_token = single["share_url"].split("#invite:")[1]
        assert "Friend 2" in str(
            (await client.get("/itinerary/api/shares", headers=headers)).json()["shares"]
        )
        async with factory() as session:
            repo = Repository(session)
            with pytest.raises(ShareUnavailable):
                await claim_share(
                    repo,
                    tenant.id,
                    people[0].id,
                    single_token,
                    recipient_binding=identities[0].external_identity,
                )
            with pytest.raises(ShareUnavailable):
                await claim_share(repo, tenant.id, people[2].id, single_token)
            await claim_share(
                repo,
                tenant.id,
                people[2].id,
                single_token,
                recipient_binding=identities[2].external_identity,
            )
            view_session = await create_access_session(
                repo, tenant.id, people[2].id, trip.id, expires_in=None
            )
            with pytest.raises(TenantScopeError):
                await resolve_access_session(repo, view_session["token"], required="edit")
            with pytest.raises(TenantScopeError):
                # The old view session cannot obtain edits through a second invitation.
                await resolve_access_session(repo, view_session["token"], required="edit")
            await session.commit()
        owner_agenda = (await client.get("/itinerary/api", headers=headers)).json()
        assert owner_agenda["recommendations"]["options"] == [{"title": "Owner-only draft"}]
        assert owner_agenda["replan_proposal"]["title"] == "Owner-only replan"
        assert owner_agenda["last_replan_change"]["summary"] == "Owner-only change"
        view_agenda_response = await client.get(
            "/itinerary/api", headers=auth(view_session["token"])
        )
        assert view_agenda_response.status_code == 200, view_agenda_response.text
        view_agenda = view_agenda_response.json()
        assert view_agenda["trip"]["access_mode"] == "view"
        assert view_agenda["recommendations"] is None
        assert view_agenda["replan_proposal"] is None
        assert view_agenda["last_replan_change"] is None
        assert view_agenda["question_options"] is None
        assert (
            await client.delete("/itinerary/api/shares/" + single["grant_id"], headers=headers)
        ).status_code == 200
        async with factory() as session:
            direct_member_session = await create_access_session(
                Repository(session), tenant.id, people[2].id, trip.id
            )
            assert direct_member_session["token"]
        member_tokens = []
        for index, person in enumerate(people[:2]):
            message = IncomingEnvelope(
                tenant_id=tenant.id,
                user_id=person.id,
                channel=Channel.WHATSAPP,
                provider="whatsapp",
                sender=f"1555000010{index}",
                external_message_id=f"claim-{index}",
                external_thread_id=f"friend-{index}",
                text="accept trip " + group_token,
                timestamp=datetime.now(UTC),
            )
            await coordinator.persist_message(message, thread_id=message.external_thread_id)
            reply = await Runtime(coordinator, graph=None)._trip_query_reply(message)
            assert "saved with edit access" in reply
            _, button = itinerary_button(reply, "https://test")
            assert button is not None
            member_tokens.append(button["url"].split("#")[1])
        with monkeypatch.context() as future:
            future.setattr(
                "vayca_agent.services.social._now", lambda: datetime(2099, 1, 1, tzinfo=UTC)
            )
            assert (await client.get("/itinerary/api", headers=public_headers)).status_code == 200
            assert (
                await client.get("/itinerary/api", headers=auth(member_tokens[0]))
            ).status_code == 200
        payload = {
            "title": "Museum together",
            "timezone": "Europe/Paris",
            "starts_local": "2026-10-02T10:00",
            "duration_minutes": 90,
            "request_id": str(uuid4()),
        }
        assert (
            await client.post("/itinerary/api/items", headers=public_headers, json=payload)
        ).status_code == 404
        assert (
            await client.post(
                "/itinerary/api/items", headers=auth(view_session["token"]), json=payload
            )
        ).status_code == 401
        added = await client.post(
            "/itinerary/api/items", headers=auth(member_tokens[0]), json=payload
        )
        assert added.status_code == 200, added.text
        assert (await client.get("/itinerary/api", headers=auth(member_tokens[1]))).json()["items"][
            0
        ]["title"] == "Museum together"
        assert (
            await client.get("/itinerary/api/shares", headers=auth(member_tokens[0]))
        ).status_code == 403
        assert (
            await client.post("/itinerary/api/preserve", headers=auth(member_tokens[0]), json={})
        ).status_code == 403
        listed = (await client.get("/itinerary/api/shares", headers=headers)).json()["shares"]
        assert (
            next(row for row in listed if row["grant_id"] == group["grant_id"])["claims_count"] == 2
        )
        assert "token" not in str(listed)
        revoked = await client.delete("/itinerary/api/shares/" + group["grant_id"], headers=headers)
        assert revoked.status_code == 200
        for token in member_tokens:
            assert (await client.get("/itinerary/api", headers=auth(token))).status_code == 401
        async with factory() as session:
            with pytest.raises(TenantScopeError):
                await create_access_session(Repository(session), tenant.id, people[0].id, trip.id)
        # A separate public link stays active, until explicitly revoked.
        assert (await client.get("/itinerary/api", headers=public_headers)).status_code == 200
        assert (
            await client.delete("/itinerary/api/shares/" + public["grant_id"], headers=headers)
        ).status_code == 200
        assert (await client.get("/itinerary/api", headers=public_headers)).status_code == 401
        preserved = (await client.post("/itinerary/api/preserve", headers=headers, json={})).json()
        assert preserved["url"].endswith("#" + owner_token)
        rotated = (
            await client.post("/itinerary/api/preserve", headers=headers, json={"rotate": True})
        ).json()
        assert (await client.get("/itinerary/api", headers=headers)).status_code == 401
        assert (await client.get("/itinerary/api", headers=auth(upgraded_token))).status_code == 401
        assert (await client.get("/itinerary/api", headers=auth(legacy_token))).status_code == 401
        assert (
            await client.get("/itinerary/api", headers=auth(rotated["url"].split("#")[1]))
        ).status_code == 200
        async with factory() as session:
            with pytest.raises(TenantScopeError):
                await resolve_access_session(Repository(session), owner_token)
