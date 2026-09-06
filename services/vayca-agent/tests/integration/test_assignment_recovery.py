"""A durable grouping choice cannot consume another photo after a restart."""

import asyncio
from datetime import date
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select
from tests.integration.test_channel_linking import envelope, setup
from tests.integration.test_inbox import expire, runtime_for
from tests.integration.test_postgres_persistence import engine, pytestmark  # noqa: F401

from vayca_agent.db.models import (
    AuditLog,
    Conversation,
    InboundWork,
    Message,
    OutboundDelivery,
    Trip,
    TripItem,
)
from vayca_agent.db.session import UnitOfWork, active_inbox
from vayca_agent.domain.enums import Channel, TripItemKind
from vayca_agent.domain.messages import MessageAttachment
from vayca_agent.services.coordinator import ApplicationCoordinator
from vayca_agent.services.inbox import process, receive
from vayca_agent.services.reservation_extractor import ReservationExtraction


async def saved_state(factory, photo_ids):
    async with factory() as session:
        return {
            "photos": [(await session.get(Message, value)).metadata_json for value in photo_ids],
            "trips": [
                (row.id, row.starts_on, row.ends_on, row.updated_at)
                for row in await session.scalars(select(Trip).order_by(Trip.id))
            ],
            "items": [
                (row.id, row.trip_id, row.starts_at, row.updated_at)
                for row in await session.scalars(select(TripItem).order_by(TripItem.id))
            ],
            "audit_ids": list(
                await session.scalars(
                    select(AuditLog.id)
                    .where(AuditLog.event_type.like("flight_%"))
                    .order_by(AuditLog.id)
                )
            ),
        }


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "decision,crash",
    [
        (decision, crash)
        for decision in ("new", "join", "date")
        for crash in ("pinned", "written", "prompt", "reply", "retry", "rollback")
    ]
    + [("join", "owner_changed")],
)
async def test_assignment_recovery_pins_photo_and_result(engine, monkeypatch, decision, crash):  # noqa: F811
    factory, tenant, _, owner, peer = await setup(engine)
    sent = []
    runtime = runtime_for(factory, sent)
    source = envelope(tenant, "").model_copy(
        update={
            "user_id": owner,
            "channel": Channel.APP,
            "provider": "private-api",
            "sender": str(owner),
        }
    )
    async with UnitOfWork(factory) as uow:
        trip = await uow.repo.create_trip(
            tenant,
            owner_user_id=owner,
            name="Original trip",
            starts_on=date(2026, 9, 24),
            ends_on=date(2026, 9, 28),
        )
        peer_trip = await uow.repo.create_trip(
            tenant,
            owner_user_id=peer,
            name="Peer trip",
            starts_on=date(2026, 9, 24),
            ends_on=date(2026, 9, 28),
        )
    photos = []
    for number in (1, 2):
        photo = source.model_copy(
            update={"external_message_id": str(uuid4()), "envelope_id": uuid4()}
        )
        row, _ = await runtime.coordinator.persist_message(
            photo, thread_id=photo.external_thread_id
        )
        extraction = ReservationExtraction(
            kind=TripItemKind.FLIGHT,
            external_id=f"DL{number}001",
            departure_airport="SEA",
            arrival_airport="SFO",
            departure_date=None if decision == "date" and number == 1 else date(2026, 9, 10),
            departure_time_local="06:00",
            arrival_time_local="08:00",
        )
        result = await runtime.coordinator.record_attachment_extraction(
            photo,
            row.id,
            0,
            MessageAttachment(filename=f"flight{number}.jpg", content_type="image/jpeg"),
            extraction,
        )
        assert result["needs_confirmation"]
        photos.append(row.id)
    before = await saved_state(factory, photos)
    metadata = (
        {}
        if decision == "date"
        else {
            "interactive_reply_id": (
                f"vayca:new:{photos[0]}"
                if decision == "new"
                else f"vayca:join:{photos[0]}:{trip.id}"
            )
        }
    )
    command = source.model_copy(
        update={
            "external_message_id": str(uuid4()),
            "envelope_id": uuid4(),
            "text": "2026-09-12" if decision == "date" else "",
            "metadata": metadata,
        }
    )
    job = await receive(
        runtime.coordinator,
        command,
        command.provider,
        command.external_message_id,
        {},
        command.external_thread_id,
    )
    work_id = UUID(job["work_id"])
    method = {
        "pinned": "_finish_trip_assignment",
        "written": "record_attachment_extraction",
        "prompt": "_finish_trip_assignment",
        "reply": "send_message_text",
        "retry": "record_attachment_extraction",
        "rollback": "record_attachment_extraction",
        "owner_changed": "_finish_trip_assignment",
    }[crash]
    original = getattr(ApplicationCoordinator, method)

    async def interrupted(self, *args, **kwargs):
        if crash not in {"pinned", "owner_changed"}:
            await original(self, *args, **kwargs)
        if crash == "retry":
            raise RuntimeError("simulated process failure after assignment")
        raise asyncio.CancelledError

    with monkeypatch.context() as patch:
        if crash == "rollback":
            original_exit = UnitOfWork.__aexit__

            async def fail_commit(self, exc_type, exc, tb):
                scope = active_inbox.get()
                if scope and exc_type is None:
                    current = await self.session.get(InboundWork, scope[2])
                    if current and current.result.get("assignment", {}).get("result"):
                        error = RuntimeError("simulated assignment commit failure")
                        await original_exit(self, RuntimeError, error, None)
                        raise error
                return await original_exit(self, exc_type, exc, tb)

            patch.setattr(UnitOfWork, "__aexit__", fail_commit)
        else:
            patch.setattr(ApplicationCoordinator, method, interrupted)
        if crash in {"retry", "rollback"}:
            assert await process(runtime, tenant, work_id) == "pending"
        else:
            with pytest.raises(asyncio.CancelledError):
                await process(runtime, tenant, work_id)
    during = await saved_state(factory, photos)
    async with factory() as session:
        work = await session.get(InboundWork, work_id)
        assert work.result["assignment"]["message_id"] == str(photos[0])
        assert ("result" in work.result["assignment"]) == (
            crash not in {"pinned", "rollback", "owner_changed"}
        )
        conversation = await session.scalar(select(Conversation))
        assert not conversation.metadata_json.get("home_base_asked")
    if crash == "rollback":
        assert during == before
    if crash == "owner_changed":
        async with UnitOfWork(factory) as uow:
            (await uow.repo.get_trip(tenant, trip.id)).owner_user_id = peer
        for attempt in range(2):
            await expire(factory, work_id)
            assert await process(runtime_for(factory, sent), tenant, work_id) == (
                "pending" if attempt == 0 else "review"
            )
        async with factory() as session:
            assert list(await session.scalars(select(TripItem))) == []
            reply = await session.scalar(select(OutboundDelivery))
            assert "interrupted" in reply.message["text"]
        assert (await saved_state(factory, photos))["photos"] == before["photos"]
        assert sent == []
        return
    await expire(factory, work_id)
    restarted = runtime_for(factory, sent)
    assert await process(restarted, tenant, work_id) == "completed"
    after = await saved_state(factory, photos)
    assert after["photos"][1] == before["photos"][1]
    assert next(row for row in after["trips"] if row[0] == peer_trip.id) == next(
        row for row in before["trips"] if row[0] == peer_trip.id
    )
    if crash not in {"pinned", "rollback"}:
        assert after == during
    if decision == "date":
        assert after["items"] == []
        assert (
            after["photos"][0]["pending_trip_assignment"]["extraction"]["departure_date"]
            == "2026-09-12"
        )
    else:
        assert len(after["items"]) == 1
        assert "pending_trip_assignment" not in after["photos"][0]
        assert (after["items"][0][1] == trip.id) == (decision == "join")
    async with factory() as session:
        replies = list(await session.scalars(select(OutboundDelivery)))
        assert len(replies) == 1
        text = replies[0].message["text"]
        assert ("DL1001" if decision == "date" else "DL2001") in text
        assert "interrupted" not in text and "home airport" not in text
    alias = await receive(
        restarted.coordinator,
        command,
        command.provider,
        str(uuid4()),
        {},
        command.external_thread_id,
    )
    assert alias["work_id"] == str(work_id)
    assert await process(restarted, tenant, work_id) == "completed"
    assert await saved_state(factory, photos) == after
    # A new, explicit command can then handle the second photo and finally ask home base.
    if decision != "date":
        next_command = command.model_copy(
            update={
                "external_message_id": str(uuid4()),
                "envelope_id": uuid4(),
                "metadata": {"interactive_reply_id": f"vayca:new:{photos[1]}"},
            }
        )
        next_job = await receive(
            restarted.coordinator,
            next_command,
            next_command.provider,
            next_command.external_message_id,
            {},
            next_command.external_thread_id,
        )
        if crash == "prompt":
            original_finish = ApplicationCoordinator._finish_trip_assignment

            async def home_prompt_crash(self, *args):
                reply = await original_finish(self, *args)
                assert "home airport" in reply
                raise asyncio.CancelledError

            with monkeypatch.context() as patch:
                patch.setattr(ApplicationCoordinator, "_finish_trip_assignment", home_prompt_crash)
                with pytest.raises(asyncio.CancelledError):
                    await process(restarted, tenant, UUID(next_job["work_id"]))
            await expire(factory, UUID(next_job["work_id"]))
            restarted = runtime_for(factory, sent)
        assert await process(restarted, tenant, UUID(next_job["work_id"])) == "completed"
        async with factory() as session:
            replies = list(
                await session.scalars(
                    select(OutboundDelivery).order_by(OutboundDelivery.created_at)
                )
            )
            assert len(replies) == 2 and "home airport" in replies[-1].message["text"]
    assert sent == []
