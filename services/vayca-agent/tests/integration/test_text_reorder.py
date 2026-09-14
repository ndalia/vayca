"""Durable text reorder preview, confirmation, undo, and conflict contracts."""

from __future__ import annotations

from copy import deepcopy
from datetime import UTC, date, datetime, timedelta
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from sqlalchemy import select
from tests.integration.test_channel_linking import envelope
from tests.integration.test_inbox import runtime_for
from tests.integration.test_postgres_persistence import engine, pytestmark  # noqa: F401

from vayca_agent.db.models import AuditLog, Conversation, TripItem
from vayca_agent.db.repositories import Repository
from vayca_agent.db.session import UnitOfWork, create_session_factory
from vayca_agent.domain.enums import Channel, TripItemKind
from vayca_agent.services.inbox import process, receive

THREAD_ID = "15550000101"
REORDER_DAY = date(2026, 10, 10)
TARGET_DAY = date(2026, 10, 11)


@pytest_asyncio.fixture
async def reorder_case(engine):  # noqa: F811
    factory = create_session_factory(engine)
    async with factory() as session:
        repo = Repository(session)
        tenant = await repo.create_tenant(f"text-reorder-{uuid4().hex}", "Text reorder")
        owner = await repo.create_user(tenant.id, display_name="Reorder owner")
        trip = await repo.create_trip(
            tenant.id,
            owner_user_id=owner.id,
            name="Text reorder trip",
            destination="Paris",
            starts_on=REORDER_DAY,
            ends_on=TARGET_DAY,
            timezone="UTC",
        )
        for item_day, kind, title, start, end in (
            (REORDER_DAY, TripItemKind.ACTIVITY, "Museum", 9, 10),
            (REORDER_DAY, TripItemKind.DINING, "Lunch", 12, 13),
            (REORDER_DAY, TripItemKind.ACTIVITY, "Gallery", 15, 16),
            (TARGET_DAY, TripItemKind.ACTIVITY, "Park", 9, 10),
            (TARGET_DAY, TripItemKind.DINING, "Dinner", 12, 13),
        ):
            await repo.create_trip_item(
                tenant.id,
                trip_id=trip.id,
                kind=kind,
                title=title,
                starts_at=datetime(item_day.year, item_day.month, item_day.day, start, tzinfo=UTC),
                ends_at=datetime(item_day.year, item_day.month, item_day.day, end, tzinfo=UTC),
                timezone="UTC",
                metadata={"plan_managed": True, "plan_status": "planned"},
            )
        conversation = await repo.create_conversation(
            tenant.id,
            owner_user_id=owner.id,
            provider="whatsapp",
            channel=Channel.WHATSAPP,
            external_thread_id=THREAD_ID,
            metadata={"active_trip_id": str(trip.id)},
        )
        await session.commit()

    return {
        "factory": factory,
        "runtime": runtime_for(factory, []),
        "tenant_id": tenant.id,
        "owner_id": owner.id,
        "conversation_id": conversation.id,
        "trip_id": trip.id,
    }


async def send_text(case, text: str) -> None:
    source = envelope(case["tenant_id"], text, THREAD_ID).model_copy(
        update={"user_id": case["owner_id"]}
    )
    queued = await receive(
        case["runtime"].coordinator,
        source,
        "whatsapp",
        source.external_message_id,
        {"text": text},
        THREAD_ID,
    )
    assert await process(case["runtime"], case["tenant_id"], UUID(queued["work_id"])) == "completed"


async def persisted(case):
    async with case["factory"]() as session:
        items = list(
            await session.scalars(
                select(TripItem)
                .where(
                    TripItem.tenant_id == case["tenant_id"],
                    TripItem.trip_id == case["trip_id"],
                )
                .order_by(TripItem.id)
            )
        )
        audits = list(
            await session.scalars(
                select(AuditLog)
                .where(
                    AuditLog.tenant_id == case["tenant_id"],
                    AuditLog.entity_type == "trip",
                    AuditLog.entity_id == case["trip_id"],
                )
                .order_by(AuditLog.created_at, AuditLog.id)
            )
        )
        conversation = await session.get(Conversation, case["conversation_id"])
        return {
            "items": {
                str(item.id): {
                    "title": item.title,
                    "starts_at": item.starts_at,
                    "ends_at": item.ends_at,
                    "metadata": deepcopy(item.metadata_json),
                }
                for item in items
            },
            "reorder_audits": [
                audit.event_type for audit in audits if audit.event_type == "agent.plan_reordered"
            ],
            "undo_audits": [
                audit.event_type for audit in audits if audit.event_type == "agent.plan_undo"
            ],
            "conversation": deepcopy(conversation.metadata_json),
        }


def ordered_titles(state, item_day):
    rows = [
        item
        for item in state["items"].values()
        if item["starts_at"].astimezone(UTC).date() == item_day
    ]
    rows.sort(
        key=lambda item: (
            item["metadata"].get("plan_order", 10_000),
            item["starts_at"],
        )
    )
    return [item["title"] for item in rows]


async def set_active_trip(case, trip_id):
    async with UnitOfWork(case["factory"]) as uow:
        conversation = await uow.session.get(Conversation, case["conversation_id"])
        conversation.metadata_json = {
            **conversation.metadata_json,
            "active_trip_id": str(trip_id),
        }


@pytest.mark.asyncio
async def test_preview_confirm_and_undo_use_the_editor_contract(reorder_case):
    before = await persisted(reorder_case)

    await send_text(reorder_case, "Move lunch before the museum")
    preview = await persisted(reorder_case)
    assert preview["items"] == before["items"]
    assert preview["reorder_audits"] == []
    assert preview["undo_audits"] == []
    assert preview["conversation"]["pending_reorder"]

    await send_text(reorder_case, "confirm reorder")
    saved = await persisted(reorder_case)
    assert ordered_titles(saved, REORDER_DAY) == ["Lunch", "Museum", "Gallery"]
    assert saved["reorder_audits"] == ["agent.plan_reordered"]
    assert saved["undo_audits"] == []
    assert saved["conversation"]["pending_reorder"] is None
    assert saved["conversation"]["recent_reorder"]

    await send_text(reorder_case, "undo last reorder")
    restored = await persisted(reorder_case)
    assert restored["items"] == before["items"]
    assert restored["reorder_audits"] == ["agent.plan_reordered"]
    assert restored["undo_audits"] == ["agent.plan_undo"]
    assert restored["conversation"]["recent_reorder"] is None


@pytest.mark.asyncio
async def test_cross_day_tomorrow_preview_confirmation_and_undo_restore_both_days(reorder_case):
    before = await persisted(reorder_case)
    museum_id = next(
        item_id for item_id, item in before["items"].items() if item["title"] == "Museum"
    )
    park_id = next(item_id for item_id, item in before["items"].items() if item["title"] == "Park")
    dinner_id = next(
        item_id for item_id, item in before["items"].items() if item["title"] == "Dinner"
    )

    await send_text(reorder_case, "Move museum to tomorrow")
    preview = await persisted(reorder_case)
    operation = preview["conversation"]["pending_reorder"]["operation"]
    assert preview["items"] == before["items"]
    assert preview["reorder_audits"] == []
    assert preview["undo_audits"] == []
    assert operation["day"] == REORDER_DAY.isoformat()
    assert operation["target_day"] == TARGET_DAY.isoformat()
    assert operation["move_item_id"] == museum_id
    assert operation["item_ids"] == [park_id, dinner_id, museum_id]

    await send_text(reorder_case, "confirm reorder")
    saved = await persisted(reorder_case)
    assert ordered_titles(saved, REORDER_DAY) == ["Lunch", "Gallery"]
    assert ordered_titles(saved, TARGET_DAY) == ["Park", "Dinner", "Museum"]
    assert saved["reorder_audits"] == ["agent.plan_reordered"]

    await send_text(reorder_case, "undo last reorder")
    restored = await persisted(reorder_case)
    assert restored["items"] == before["items"]
    assert restored["undo_audits"] == ["agent.plan_undo"]


@pytest.mark.asyncio
async def test_cross_day_before_after_requires_and_persists_exact_target(reorder_case):
    before = await persisted(reorder_case)
    museum_id = next(
        item_id for item_id, item in before["items"].items() if item["title"] == "Museum"
    )
    park_id = next(item_id for item_id, item in before["items"].items() if item["title"] == "Park")
    dinner_id = next(
        item_id for item_id, item in before["items"].items() if item["title"] == "Dinner"
    )

    await send_text(
        reorder_case,
        "Move museum on 2026-10-10 before park on 2026-10-11",
    )
    preview = await persisted(reorder_case)
    operation = preview["conversation"]["pending_reorder"]["operation"]
    assert preview["items"] == before["items"]
    assert operation["move_item_id"] == museum_id
    assert operation["target_day"] == TARGET_DAY.isoformat()
    assert operation["item_ids"] == [museum_id, park_id, dinner_id]

    await send_text(reorder_case, "confirm reorder")
    saved = await persisted(reorder_case)
    assert ordered_titles(saved, TARGET_DAY) == ["Museum", "Park", "Dinner"]
    assert saved["items"][museum_id]["starts_at"].date() == TARGET_DAY


@pytest.mark.asyncio
async def test_pending_and_undo_are_guarded_by_the_active_trip(reorder_case):
    await send_text(reorder_case, "Move museum to tomorrow")
    before_confirm = await persisted(reorder_case)
    other_trip_id = uuid4()
    await set_active_trip(reorder_case, other_trip_id)

    await send_text(reorder_case, "confirm reorder")
    blocked_confirm = await persisted(reorder_case)
    assert blocked_confirm["items"] == before_confirm["items"]
    assert blocked_confirm["reorder_audits"] == []
    assert blocked_confirm["conversation"]["pending_reorder"]

    await set_active_trip(reorder_case, reorder_case["trip_id"])
    await send_text(reorder_case, "confirm reorder")
    saved = await persisted(reorder_case)
    await set_active_trip(reorder_case, other_trip_id)

    await send_text(reorder_case, "undo last reorder")
    blocked_undo = await persisted(reorder_case)
    assert blocked_undo["items"] == saved["items"]
    assert blocked_undo["undo_audits"] == []
    assert blocked_undo["conversation"]["recent_reorder"]

    await set_active_trip(reorder_case, reorder_case["trip_id"])
    await send_text(reorder_case, "undo last reorder")


@pytest.mark.asyncio
async def test_malformed_pending_expiry_is_safe_and_does_not_mutate(reorder_case):
    await send_text(reorder_case, "Move museum to tomorrow")
    before_confirm = await persisted(reorder_case)
    async with UnitOfWork(reorder_case["factory"]) as uow:
        conversation = await uow.session.get(Conversation, reorder_case["conversation_id"])
        pending = dict(conversation.metadata_json["pending_reorder"])
        pending["expires_at"] = "not-a-timestamp"
        conversation.metadata_json = {
            **conversation.metadata_json,
            "pending_reorder": pending,
        }

    await send_text(reorder_case, "confirm reorder")
    after = await persisted(reorder_case)
    assert after["items"] == before_confirm["items"]
    assert after["reorder_audits"] == []
    assert after["undo_audits"] == []


@pytest.mark.asyncio
async def test_ambiguous_repeated_meals_do_not_mutate_the_itinerary(reorder_case):
    async with UnitOfWork(reorder_case["factory"]) as uow:
        await uow.repo.create_trip_item(
            reorder_case["tenant_id"],
            trip_id=reorder_case["trip_id"],
            kind=TripItemKind.DINING,
            title="Lunch",
            starts_at=datetime(2026, 10, 10, 14, tzinfo=UTC),
            ends_at=datetime(2026, 10, 10, 15, tzinfo=UTC),
            timezone="UTC",
            metadata={"plan_managed": True, "plan_status": "planned"},
        )
    before = await persisted(reorder_case)

    await send_text(reorder_case, "Move lunch before the museum")
    after = await persisted(reorder_case)
    assert after["items"] == before["items"]
    assert after["reorder_audits"] == []
    assert after["undo_audits"] == []
    assert after["conversation"].get("pending_reorder") is None


@pytest.mark.asyncio
async def test_stale_revision_conflict_rolls_back_reorder(reorder_case):
    await send_text(reorder_case, "Move lunch before the museum")
    async with UnitOfWork(reorder_case["factory"]) as uow:
        item = await uow.session.scalar(
            select(TripItem).where(
                TripItem.tenant_id == reorder_case["tenant_id"],
                TripItem.trip_id == reorder_case["trip_id"],
                TripItem.title == "Museum",
            )
        )
        item.metadata_json = {**item.metadata_json, "operator_touch": True}
        item.updated_at = datetime.now(UTC) + timedelta(seconds=1)
    before_confirm = await persisted(reorder_case)

    await send_text(reorder_case, "confirm reorder")
    after_conflict = await persisted(reorder_case)
    assert after_conflict["items"] == before_confirm["items"]
    assert after_conflict["reorder_audits"] == []
    assert after_conflict["undo_audits"] == []
    assert after_conflict["conversation"]["pending_reorder"] is None
