"""Durable traveler itinerary snapshots, approvals, reorder guards and undo."""

import json
from datetime import UTC, date, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import select
from tests.integration.test_channel_linking import envelope, setup
from tests.integration.test_postgres_persistence import engine, pytestmark  # noqa: F401

from vayca_agent.api import itinerary as itinerary_api
from vayca_agent.api.itinerary import DraftDayApproval, DuplicateCleanupRequest
from vayca_agent.db.models import AuditLog, Conversation
from vayca_agent.db.repositories import TenantScopeError
from vayca_agent.db.session import UnitOfWork
from vayca_agent.domain.enums import TripItemKind
from vayca_agent.services.coordinator import ApplicationCoordinator
from vayca_agent.services.plans import (
    PlanConflict,
    PlanCreate,
    PlanInput,
    PlanReorder,
    PlanUndo,
    agenda,
    hide_duplicate_items,
    issue_grant,
    reorder_plans,
    save_plan,
    undo_plans,
)
from vayca_agent.services.weather import WeatherService


def draft_payload(*, overlap=False):
    second_start = "2026-10-01T09:30" if overlap else "2026-10-01T11:00"
    second_end = "2026-10-01T10:30" if overlap else "2026-10-01T12:00"
    options = [
        {
            "title": "Museum",
            "kind": "activity",
            "location": "Paris",
            "reason": "A quiet morning",
            "source_url": "https://example.com/museum",
            "source_title": "Museum source",
            "verification_level": "checked",
        },
        {
            "title": "Cafe",
            "kind": "dining",
            "location": "Paris",
            "reason": "A nearby lunch",
            "source_url": "https://example.com/cafe",
            "source_title": "Cafe source",
            "verification_level": "checked",
        },
    ]
    return {
        "options": options,
        "itinerary": {
            "days": [
                {
                    "date": "2026-10-01",
                    "option_indices": [0, 1],
                    "schedule": [
                        {
                            "option_index": 0,
                            "starts_local": "2026-10-01T09:00",
                            "ends_local": "2026-10-01T10:00",
                            "visit_minutes": 60,
                            "travel_minutes": 0,
                            "travel_mode": "walking",
                        },
                        {
                            "option_index": 1,
                            "starts_local": second_start,
                            "ends_local": second_end,
                            "visit_minutes": 60,
                            "travel_minutes": 0,
                            "travel_mode": "walking",
                        },
                    ],
                }
            ],
            "preferences": {"stops_per_day": 2},
        },
    }


def same_instant(left, right):
    values = []
    for value in (left, right):
        current = datetime.fromisoformat(value)
        if current.tzinfo is None:
            current = current.replace(tzinfo=UTC)
        values.append(current.astimezone(UTC))
    return values[0] == values[1]


async def owner_context(database_engine, *, overlap=False):
    factory, tenant, _, owner, peer = await setup(database_engine)
    coordinator = ApplicationCoordinator(factory)
    source = envelope(tenant, "").model_copy(update={"user_id": owner})
    message, _ = await coordinator.persist_message(source, thread_id=source.external_thread_id)
    async with UnitOfWork(factory) as uow:
        trip = await uow.repo.create_trip(
            tenant,
            owner_user_id=owner,
            name="Paris trip",
            destination="Paris",
            starts_on=date(2026, 10, 1),
            ends_on=date(2026, 10, 2),
            timezone="Europe/Paris",
        )
        conversation = await uow.session.get(Conversation, message.conversation_id)
        conversation.metadata_json = {
            "active_trip_id": str(trip.id),
            "itinerary_drafts": {str(trip.id): draft_payload(overlap=overlap)},
        }
        token = await issue_grant(uow.repo, source, trip.id)
    return factory, coordinator, source, tenant, owner, peer, trip, token


@pytest.mark.asyncio
async def test_exact_duplicate_saves_are_rejected(engine):  # noqa: F811
    factory, _, _, tenant, owner, _, trip, _ = await owner_context(engine)
    plan = PlanInput(
        title="Rijksmuseum",
        kind="activity",
        location="Museumplein 1",
        starts_local="2026-10-01T10:00",
        duration_minutes=60,
        timezone="Europe/Paris",
    )
    async with UnitOfWork(factory) as uow:
        await save_plan(uow.repo, tenant, owner, trip.id, plan)
        with pytest.raises(PlanConflict, match="identical plan"):
            await save_plan(uow.repo, tenant, owner, trip.id, plan.model_copy())
        distinct_time = plan.model_copy(update={"starts_local": datetime(2026, 10, 1, 11)})
        await save_plan(uow.repo, tenant, owner, trip.id, distinct_time)


@pytest.mark.asyncio
async def test_owner_can_hide_exact_duplicates_without_touching_protected_items(engine):  # noqa: F811
    factory, coordinator, _, tenant, owner, peer, trip, token = await owner_context(engine)
    start = datetime(2026, 10, 1, 8, tzinfo=UTC)
    async with UnitOfWork(factory) as uow:
        protected = await uow.repo.create_trip_item(
            tenant,
            trip_id=trip.id,
            kind=TripItemKind.ACTIVITY,
            title="Rijksmuseum",
            starts_at=start,
            ends_at=start.replace(hour=9),
            timezone="Europe/Paris",
            location="Museumplein 1",
            metadata={"plan_status": "booked"},
        )
        duplicate = await uow.repo.create_trip_item(
            tenant,
            trip_id=trip.id,
            kind=TripItemKind.ACTIVITY,
            title="Rijksmuseum",
            starts_at=start,
            ends_at=start.replace(hour=9),
            timezone="Europe/Paris",
            location="Museumplein 1",
            metadata={"plan_managed": True, "plan_status": "planned"},
        )
        before = await agenda(uow.repo, tenant, owner, trip.id)
        assert before["warnings"] == []
        revision = before["trip"]["revision"]
    response = await itinerary_api.get_agenda((coordinator, (tenant, owner, trip.id), token))
    review = json.loads(response.body)["duplicate_review"]
    assert len(review) == 1
    assert review[0]["keep"]["id"] == str(protected.id)
    assert review[0]["duplicates"][0]["id"] == str(duplicate.id)

    cleaned = await itinerary_api.cleanup_duplicates(
        DuplicateCleanupRequest(
            item_ids=[duplicate.id],
            expected_revision=datetime.fromisoformat(revision),
            request_id=uuid4(),
        ),
        (coordinator, (tenant, owner, trip.id), token),
    )
    assert cleaned.status_code == 200
    payload = json.loads(cleaned.body)
    assert payload["duplicate_cleanup"]["hidden_item_ids"] == [str(duplicate.id)]

    refreshed = json.loads(
        (await itinerary_api.get_agenda((coordinator, (tenant, owner, trip.id), token))).body
    )
    assert [item["id"] for item in refreshed["items"]] == [str(protected.id)]
    assert refreshed["duplicate_review"] == []
    async with UnitOfWork(factory) as uow:
        rows = {row.id: row for row in await uow.repo.list_trip_items(tenant, trip.id)}
        assert rows[duplicate.id].metadata_json["plan_visibility"] == "hidden_duplicate"
        assert rows[protected.id].metadata_json.get("plan_visibility") is None
        current = await agenda(uow.repo, tenant, owner, trip.id)
        with pytest.raises(TenantScopeError):
            await hide_duplicate_items(
                uow.repo,
                tenant,
                peer,
                trip.id,
                [protected.id],
                datetime.fromisoformat(current["trip"]["revision"]),
                uuid4(),
            )


@pytest.mark.asyncio
async def test_existing_draft_is_frozen_once_and_get_never_reschedules(engine, monkeypatch):  # noqa: F811
    factory, coordinator, source, tenant, owner, _, trip, token = await owner_context(engine)
    auth = (coordinator, (tenant, owner, trip.id), token)
    first = json.loads((await itinerary_api.get_agenda(auth)).body)
    frozen = first["recommendations"]
    assert frozen["id"] == frozen["draft_id"]
    assert frozen["version"] == 1
    assert frozen["provenance"]["schema"] == "itinerary-draft-provenance.v1"
    assert frozen["options"][0]["provenance"]["source_url"] == frozen["options"][0]["source_url"]

    def scheduler_must_not_run(*_args, **_kwargs):
        raise AssertionError("an existing persisted draft must not be rescheduled")

    monkeypatch.setattr(itinerary_api, "build_day_draft", scheduler_must_not_run)
    async with UnitOfWork(factory) as uow:
        await save_plan(
            uow.repo,
            tenant,
            owner,
            trip.id,
            PlanInput(
                title="Booked lunch",
                kind="dining",
                status="booked",
                starts_local="2026-10-01T13:00",
                duration_minutes=60,
                timezone="Europe/Paris",
            ),
        )
    second = json.loads((await itinerary_api.get_agenda(auth)).body)
    assert second["recommendations"] == frozen


@pytest.mark.asyncio
async def test_day_approval_is_atomic_and_idempotent(engine):  # noqa: F811
    factory, coordinator, source, tenant, owner, _, trip, token = await owner_context(engine)
    auth = (coordinator, (tenant, owner, trip.id), token)
    frozen = json.loads((await itinerary_api.get_agenda(auth)).body)["recommendations"]
    request_id = uuid4()
    body = DraftDayApproval(draft_version=frozen["version"], request_id=request_id)
    first = await itinerary_api.approve_day(UUID(frozen["draft_id"]), date(2026, 10, 1), body, auth)
    repeated = await itinerary_api.approve_day(
        UUID(frozen["draft_id"]), date(2026, 10, 1), body, auth
    )
    assert first.status_code == repeated.status_code == 200
    assert json.loads(repeated.body)["already_applied"] is True
    async with UnitOfWork(factory) as uow:
        items = await uow.repo.list_trip_items(tenant, trip.id)
        assert len(items) == 2
        conversation = await uow.session.get(Conversation, UUID(token.split(".", 1)[0]))
        approvals = conversation.metadata_json["itinerary_approvals"]
        approval = approvals[next(iter(approvals))]
        item_ids = [str(item.id) for item in items]
        assert approval["item_ids"] == item_ids
        stored_draft = conversation.metadata_json["itinerary_drafts"][str(trip.id)]
        stored_day = stored_draft["itinerary"]["days"][0]
        assert stored_draft["version"] == frozen["version"]
        assert stored_day["schedule"] == frozen["itinerary"]["days"][0]["schedule"]
        assert stored_day["existing_item_ids"] == item_ids


@pytest.mark.asyncio
async def test_day_approval_rejects_overlap_before_any_item_write(engine):  # noqa: F811
    factory, coordinator, source, tenant, owner, _, trip, token = await owner_context(
        engine, overlap=True
    )
    auth = (coordinator, (tenant, owner, trip.id), token)
    frozen = json.loads((await itinerary_api.get_agenda(auth)).body)["recommendations"]
    from fastapi import HTTPException

    with pytest.raises(HTTPException) as failure:
        await itinerary_api.approve_day(
            UUID(frozen["draft_id"]),
            date(2026, 10, 1),
            DraftDayApproval(draft_version=frozen["version"], request_id=uuid4()),
            auth,
        )
    assert failure.value.status_code == 409
    async with UnitOfWork(factory) as uow:
        assert not await uow.repo.list_trip_items(tenant, trip.id)


@pytest.mark.asyncio
async def test_day_approval_reuses_a_saved_matching_stop(engine):  # noqa: F811
    factory, coordinator, _, tenant, owner, _, trip, token = await owner_context(engine)
    async with UnitOfWork(factory) as uow:
        existing = await save_plan(
            uow.repo,
            tenant,
            owner,
            trip.id,
            PlanInput(
                title="Museum",
                kind="activity",
                location="Paris",
                starts_local="2026-10-01T09:00",
                duration_minutes=60,
                timezone="Europe/Paris",
            ),
        )
    auth = (coordinator, (tenant, owner, trip.id), token)
    frozen = json.loads((await itinerary_api.get_agenda(auth)).body)["recommendations"]

    response = await itinerary_api.approve_day(
        UUID(frozen["draft_id"]),
        date(2026, 10, 1),
        DraftDayApproval(draft_version=frozen["version"], request_id=uuid4()),
        auth,
    )

    assert response.status_code == 200
    payload = json.loads(response.body)
    assert payload["approval"]["item_ids"][0] == existing["id"]
    assert {item["title"] for item in payload["items"]} == {"Museum", "Cafe"}
    async with UnitOfWork(factory) as uow:
        assert len(await uow.repo.list_trip_items(tenant, trip.id)) == 2


@pytest.mark.asyncio
async def test_reorder_keeps_fixed_items_and_undo_restores_versioned_snapshot(engine):  # noqa: F811
    factory, coordinator, source, tenant, owner, _, trip, token = await owner_context(engine)
    async with UnitOfWork(factory) as uow:
        first = await save_plan(
            uow.repo,
            tenant,
            owner,
            trip.id,
            PlanCreate(
                title="First stop",
                starts_local="2026-10-01T09:00",
                duration_minutes=60,
                timezone="Europe/Paris",
                request_id=uuid4(),
            ),
        )
        second = await save_plan(
            uow.repo,
            tenant,
            owner,
            trip.id,
            PlanCreate(
                title="Second stop",
                starts_local="2026-10-01T11:00",
                duration_minutes=60,
                timezone="Europe/Paris",
                request_id=uuid4(),
            ),
        )
        original_view = await agenda(uow.repo, tenant, owner, trip.id)
        reorder = PlanReorder(
            day=date(2026, 10, 1),
            item_ids=[UUID(second["id"]), UUID(first["id"])],
            expected_revision=datetime.fromisoformat(original_view["trip"]["revision"]),
            request_id=uuid4(),
            trip_id=trip.id,
            actor_user_id=owner,
            access_mode="owner",
        )
        result = await reorder_plans(uow.repo, tenant, owner, trip.id, reorder)
        snapshot_id = UUID(result["change"]["snapshot_id"])
        undo = PlanUndo(
            snapshot_id=snapshot_id,
            expected_revision=datetime.fromisoformat(result["trip"]["revision"]),
            request_id=uuid4(),
            trip_id=trip.id,
            actor_user_id=owner,
            access_mode="owner",
        )
        restored = await undo_plans(uow.repo, tenant, owner, trip.id, undo)
        repeated = await undo_plans(uow.repo, tenant, owner, trip.id, undo)
        assert restored["undo"]["already_applied"] is False
        assert repeated["undo"]["already_applied"] is True
        assert [item["title"] for item in restored["items"] if item["editable"]] == [
            "First stop",
            "Second stop",
        ]
        audit = await uow.session.scalar(
            select(AuditLog).where(
                AuditLog.tenant_id == tenant,
                AuditLog.id == snapshot_id,
                AuditLog.event_type == "agent.plan_reordered",
            )
        )
        assert audit and audit.details["snapshot"]["version"] == 1


@pytest.mark.asyncio
async def test_cross_day_move_snapshots_both_days_and_refuses_fixed_source(engine):  # noqa: F811
    factory, coordinator, source, tenant, owner, _, trip, token = await owner_context(engine)
    async with UnitOfWork(factory) as uow:
        source_item = await save_plan(
            uow.repo,
            tenant,
            owner,
            trip.id,
            PlanCreate(
                title="Source stop",
                starts_local="2026-10-01T09:00",
                duration_minutes=60,
                timezone="Europe/Paris",
                request_id=uuid4(),
            ),
        )
        fixed_source = await save_plan(
            uow.repo,
            tenant,
            owner,
            trip.id,
            PlanCreate(
                title="Booked source",
                status="booked",
                starts_local="2026-10-01T13:00",
                duration_minutes=60,
                timezone="Europe/Paris",
                request_id=uuid4(),
            ),
        )
        target_item = await save_plan(
            uow.repo,
            tenant,
            owner,
            trip.id,
            PlanCreate(
                title="Target stop",
                starts_local="2026-10-02T11:00",
                duration_minutes=60,
                timezone="Europe/Paris",
                request_id=uuid4(),
            ),
        )
        original = await agenda(uow.repo, tenant, owner, trip.id)
        move = PlanReorder(
            day=date(2026, 10, 1),
            target_day=date(2026, 10, 2),
            move_item_id=UUID(source_item["id"]),
            item_ids=[UUID(target_item["id"]), UUID(source_item["id"])],
            expected_revision=datetime.fromisoformat(original["trip"]["revision"]),
            request_id=uuid4(),
            recalculate=True,
            trip_id=trip.id,
            actor_user_id=owner,
            access_mode="owner",
        )
        result = await reorder_plans(uow.repo, tenant, owner, trip.id, move)
        repeated = await reorder_plans(uow.repo, tenant, owner, trip.id, move)
        assert result["change"]["already_applied"] is False
        assert repeated["change"]["already_applied"] is True
        moved_after = next(item for item in result["items"] if item["id"] == source_item["id"])
        fixed_after = next(item for item in result["items"] if item["id"] == fixed_source["id"])
        assert moved_after["starts_local"].startswith("2026-10-02T12:00")
        assert fixed_after["starts_local"].startswith("2026-10-01T13:00")

        snapshot_id = UUID(result["change"]["snapshot_id"])
        audit = await uow.session.scalar(
            select(AuditLog).where(
                AuditLog.tenant_id == tenant,
                AuditLog.id == snapshot_id,
                AuditLog.event_type == "agent.plan_reordered",
            )
        )
        assert audit
        snapshot_days = audit.details["snapshot"]["days"]
        assert [record["day"] for record in snapshot_days] == [
            "2026-10-01",
            "2026-10-02",
        ]
        source_snapshot = snapshot_days[0]["items"]
        moved_snapshot = next(item for item in source_snapshot if item["id"] == source_item["id"])
        assert same_instant(moved_snapshot["starts_at"], source_item["starts_at"])

        undo = PlanUndo(
            snapshot_id=snapshot_id,
            expected_revision=datetime.fromisoformat(result["trip"]["revision"]),
            request_id=uuid4(),
            trip_id=trip.id,
            actor_user_id=owner,
            access_mode="owner",
        )
        restored = await undo_plans(uow.repo, tenant, owner, trip.id, undo)
        restored_items = {item["id"]: item for item in restored["items"]}
        assert restored_items[source_item["id"]]["starts_local"].startswith("2026-10-01T09:00")
        assert restored_items[target_item["id"]]["starts_local"].startswith("2026-10-02T11:00")
        assert restored_items[fixed_source["id"]]["starts_local"].startswith("2026-10-01T13:00")

        fixed_move = PlanReorder(
            day=date(2026, 10, 1),
            target_day=date(2026, 10, 2),
            move_item_id=UUID(fixed_source["id"]),
            item_ids=[UUID(target_item["id"]), UUID(fixed_source["id"])],
            expected_revision=datetime.fromisoformat(restored["trip"]["revision"]),
            request_id=uuid4(),
            trip_id=trip.id,
            actor_user_id=owner,
            access_mode="owner",
        )
        with pytest.raises(ValueError, match="timing stays fixed"):
            await reorder_plans(uow.repo, tenant, owner, trip.id, fixed_move)


@pytest.mark.asyncio
async def test_live_weather_is_cached_and_unavailable_to_public_shares(engine):  # noqa: F811
    from vayca_agent.api.itinerary import _current_or_next_stop, get_live_weather
    from vayca_agent.db.models import TripAccess
    from vayca_agent.domain.providers import WeatherForecast
    from vayca_agent.services.social import claim_share, create_access_session, create_share

    factory, coordinator, _, tenant, owner, peer, trip, token = await owner_context(engine)
    now = datetime.now(UTC)
    started = {
        "kind": "activity",
        "status": "planned",
        "title": "Open-ended current stop",
        "starts_at": (now - timedelta(minutes=20)).isoformat(),
        "timezone": "UTC",
    }
    future_stop = {
        "kind": "activity",
        "status": "planned",
        "title": "Future activity",
        "starts_at": (now + timedelta(minutes=20)).isoformat(),
        "timezone": "UTC",
    }
    current_view = {"trip": {"timezone": "UTC"}, "items": [started, future_stop]}
    current = _current_or_next_stop(current_view, now)
    assert current is not None and current["title"] == "Open-ended current stop"
    next_stop = _current_or_next_stop(current_view, now + timedelta(minutes=20))
    assert next_stop is not None and next_stop["title"] == "Future activity"

    midnight = datetime(2026, 10, 9, 0, 15, tzinfo=UTC)
    overnight_stop = {
        "kind": "activity",
        "status": "planned",
        "title": "Overnight stop",
        "starts_at": "2026-10-08T23:30:00+00:00",
        "ends_at": "2026-10-09T01:00:00+00:00",
        "timezone": "UTC",
    }
    after_midnight_stop = {
        "kind": "activity",
        "status": "planned",
        "title": "After midnight stop",
        "starts_at": "2026-10-09T01:30:00+00:00",
        "timezone": "UTC",
    }
    overnight_view = {
        "trip": {"timezone": "UTC"},
        "items": [overnight_stop, after_midnight_stop],
    }
    current_overnight = _current_or_next_stop(overnight_view, midnight)
    assert current_overnight is not None and current_overnight["title"] == "Overnight stop"
    after_overnight = _current_or_next_stop(overnight_view, midnight + timedelta(minutes=45))
    assert after_overnight is not None and after_overnight["title"] == "After midnight stop"

    upcoming = _current_or_next_stop(
        {
            "trip": {"timezone": "UTC"},
            "items": [
                {
                    "kind": "activity",
                    "status": "planned",
                    "starts_at": (now + timedelta(minutes=20)).isoformat(),
                    "timezone": "UTC",
                }
            ],
        },
        now,
    )
    assert upcoming is not None

    class Weather:
        name = "fixture"
        calls = 0

        async def forecast(self, latitude, longitude, *, at):
            self.calls += 1
            return WeatherForecast(
                latitude=latitude,
                longitude=longitude,
                forecast_at=at,
                summary="light rain",
                temperature_c=19.5,
                precipitation_probability=0.7,
                source=self.name,
                fetched_at=datetime.now(UTC),
            )

    weather = Weather()
    coordinator.weather_service = WeatherService(weather)
    async with UnitOfWork(factory) as uow:
        await uow.repo.create_trip_item(
            tenant,
            trip_id=trip.id,
            kind=TripItemKind.ACTIVITY,
            title="Current stop",
            starts_at=now - timedelta(minutes=15),
            ends_at=now + timedelta(minutes=30),
            timezone="UTC",
            location="Paris",
            metadata={"plan_status": "planned", "latitude": 48.8566, "longitude": 2.3522},
        )

    auth = (coordinator, (tenant, owner, trip.id), token)
    first = json.loads((await get_live_weather(auth)).body)
    second = json.loads((await get_live_weather(auth)).body)
    assert first["status"] == second["status"] == "available"
    assert first["stop_title"] == "Current stop"
    assert first["forecast"]["summary"] == "light rain"
    assert first["forecast"]["source"] == "fixture"
    assert weather.calls == 1

    with pytest.raises(HTTPException) as public_error:
        await get_live_weather((coordinator, (tenant, owner, trip.id), "share:public-token"))
    assert public_error.value.status_code == 403
    assert weather.calls == 1

    async with UnitOfWork(factory) as uow:
        edit_share = await create_share(
            uow.repo,
            tenant,
            owner,
            trip.id,
            permissions={"view": True, "edit": True},
        )
        await claim_share(uow.repo, tenant, peer, edit_share["token"])
        edit_session = await create_access_session(uow.repo, tenant, peer, trip.id, mode="edit")
        access = await uow.session.scalar(
            select(TripAccess).where(
                TripAccess.tenant_id == tenant,
                TripAccess.trip_id == trip.id,
                TripAccess.user_id == peer,
            )
        )
        access.permission_set = {"view": True, "edit": False}
    with pytest.raises(HTTPException) as revoked_edit:
        await get_live_weather((coordinator, (tenant, peer, trip.id), edit_session["token"]))
    assert revoked_edit.value.status_code == 404
    assert weather.calls == 1

    class LocationWeather:
        name = "location-fixture"
        queries = []

        async def get_weather(self, location, *, date, days):
            self.queries.append((location, date, days))
            return WeatherForecast(
                latitude=48.8566,
                longitude=2.3522,
                forecast_at=datetime.now(UTC),
                summary="clear",
                temperature_c=20,
                precipitation_probability=0,
                source=self.name,
                fetched_at=datetime.now(UTC),
            )

    location_weather = LocationWeather()
    coordinator.weather_service = WeatherService(location_weather)
    location_result = json.loads((await get_live_weather(auth)).body)
    assert location_result["status"] == "available"
    assert location_result["forecast_for"] == "today"
    assert location_weather.queries[0][0] == "Paris"

    class FutureWeather:
        async def forecast(self, latitude, longitude, *, at):
            return WeatherForecast(
                latitude=latitude,
                longitude=longitude,
                forecast_at=at,
                summary="light rain",
                temperature_c=19.5,
                precipitation_probability=0.7,
                source="future-fixture",
                fetched_at=datetime.now(UTC) + timedelta(minutes=10),
            )

    coordinator.weather_service = WeatherService(FutureWeather())
    future = json.loads((await get_live_weather(auth)).body)
    assert future["status"] == "unavailable"

    class UnavailableWeather:
        async def forecast(self, latitude, longitude, *, at):
            raise RuntimeError("provider unavailable")

    coordinator.weather_service = WeatherService(UnavailableWeather())
    unavailable = json.loads((await get_live_weather(auth)).body)
    assert unavailable["status"] == "unavailable"
    assert unavailable["stop_title"] == "Current stop"

    async with UnitOfWork(factory) as uow:
        await uow.repo.create_trip_item(
            tenant,
            trip_id=trip.id,
            kind=TripItemKind.ACTIVITY,
            title="Location-only stop",
            starts_at=now - timedelta(minutes=35),
            ends_at=now + timedelta(minutes=25),
            timezone="UTC",
            location="Cafe near the park",
            metadata={"plan_status": "planned"},
        )
    coordinator.weather_service = WeatherService(weather)
    no_coordinates = json.loads((await get_live_weather(auth)).body)
    assert no_coordinates["status"] == "unavailable"
    assert no_coordinates["stop_title"] == "Location-only stop"
    assert "map pin" in no_coordinates["message"]
