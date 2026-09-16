"""Durable traveler itinerary snapshots, approvals, reorder guards and undo."""

import json
from datetime import UTC, date, datetime
from uuid import UUID, uuid4

import pytest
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
