"""Durable photo checkpoints and one outbox summary after the batch quiet window."""

import hashlib
import json
from datetime import UTC, datetime, timedelta
from pathlib import PurePath
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

from sqlalchemy import select, text

from vayca_agent.db.models import InboundWork, PhotoBatch
from vayca_agent.db.session import InboxLeaseLost, UnitOfWork, check_inbox_claim
from vayca_agent.domain.enums import TripItemKind
from vayca_agent.domain.messages import IncomingEnvelope, MessageAttachment
from vayca_agent.domain.providers import FlightObservation

from .reservation_extractor import (
    ReservationDocumentExtraction,
    ReservationExtraction,
    ReservationExtractor,
)

SUMMARY_PROVIDER = "internal-photo-summary"
QUIET_SECONDS = 5


async def complete_batch(session, work):
    if work.provider != SUMMARY_PROVIDER:
        return
    batch = await session.scalar(
        select(PhotoBatch)
        .where(
            PhotoBatch.tenant_id == work.tenant_id,
            PhotoBatch.user_id == work.user_id,
            PhotoBatch.id == UUID(work.webhook_id),
        )
        .with_for_update()
    )
    if batch is None:
        raise ValueError("photo summary is outside its owner scope")
    batch.status = "completed"


async def _lock(session, key):
    value = int.from_bytes(hashlib.sha256(key.encode()).digest()[:8], signed=True)
    await session.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": value})


async def join_batch(uow, work, envelope):
    key = hashlib.sha256(
        json.dumps(
            [
                str(work.tenant_id),
                str(work.user_id),
                envelope.provider,
                envelope.channel.value,
                envelope.external_thread_id or envelope.sender,
            ]
        ).encode()
    ).hexdigest()
    await _lock(uow.session, key)
    batch = await uow.session.scalar(
        select(PhotoBatch)
        .where(
            PhotoBatch.tenant_id == work.tenant_id,
            PhotoBatch.user_id == work.user_id,
            PhotoBatch.batch_key == key,
            PhotoBatch.status == "open",
        )
        .with_for_update()
    )
    if batch is None:
        batch = PhotoBatch(
            id=uuid4(),
            tenant_id=work.tenant_id,
            user_id=work.user_id,
            batch_key=key,
            status="open",
            work_ids=[],
        )
        uow.session.add(batch)
    batch.work_ids = [*batch.work_ids, str(work.id)]
    batch.ready_at = datetime.now(UTC) + timedelta(seconds=QUIET_SECONDS)
    work.result = {"batch_id": str(batch.id), "media": {}}


async def checkpoint(coordinator, state=None):
    async with coordinator._unit_of_work() as uow:
        work = await check_inbox_claim(uow.session)
        if work is None:
            raise ValueError("photo processing requires an active inbox claim")
        if state is not None:
            work.result = state
        return dict(work.result)


async def extract(runtime, envelope, message):
    run_id = None
    start_run = getattr(runtime.coordinator, "start_agent_run", None)
    if callable(start_run) and envelope.user_id is not None:
        try:
            run_id = await start_run(envelope, task_type="reservation_extraction")
            if run_id is not None:
                envelope = envelope.model_copy(
                    update={
                        "metadata": {
                            **envelope.metadata,
                            "agent_run_id": str(run_id),
                        }
                    }
                )
        except Exception:
            run_id = None
    try:
        await _extract(runtime, envelope, message, run_id)
    except Exception:
        finish_run = getattr(runtime.coordinator, "finish_agent_run", None)
        if callable(finish_run):
            await finish_run(envelope, run_id, status="failed", text=None)
        raise
    finish_run = getattr(runtime.coordinator, "finish_agent_run", None)
    if callable(finish_run):
        await finish_run(envelope, run_id, status="awaiting_summary", text=None)


async def _extract(runtime, envelope, message, run_id=None):
    state = await checkpoint(runtime.coordinator)
    state["message_id"] = str(message.id)
    if run_id is not None:
        state["agent_run_id"] = str(run_id)
    if runtime.attachment_service is None or runtime.reservation_extractor is None:
        raise ValueError("photo extraction is not configured")

    async def run(index, incoming):
        photo = state["media"].setdefault(str(index), {})
        if "stored" not in photo:
            if incoming.storage_key is not None:
                raise ValueError("external storage keys are not accepted")
            name = PurePath(incoming.filename).name or f"attachment-{index + 1}"
            storage_key = f"{envelope.tenant_id}/messages/{message.id}/{index}-{name}"
            content = None
            if incoming.attachment_id is not None:
                incoming = await runtime.coordinator.owned_attachment(
                    envelope.tenant_id, envelope.user_id, incoming.attachment_id
                )
            else:
                storage = getattr(runtime.attachment_service, "storage", None)
                if storage is not None:
                    # Recover a completed private write made before its DB checkpoint.
                    content = await storage.get(storage_key)
            if incoming.attachment_id is None and incoming.external_id and content is None:
                adapter = runtime.channel_registry.get(envelope.provider)
                downloaded = await adapter.download_attachment(incoming.external_id)
                content = downloaded.content
                incoming = incoming.model_copy(
                    update={
                        "content_type": downloaded.content_type,
                        "size_bytes": downloaded.size_bytes,
                    }
                )
            if incoming.attachment_id and incoming.storage_key:
                stored = incoming
            else:
                stored = await runtime.attachment_service.capture(
                    incoming,
                    storage_key=storage_key,
                    content=content,
                )
            photo["stored"] = stored.model_dump(mode="json")
            await checkpoint(runtime.coordinator, state)
        stored = MessageAttachment.model_validate(photo["stored"])
        if "document" not in photo:
            extractor = getattr(runtime.reservation_extractor, "extract_document", None)
            if extractor is None:
                reservation = await runtime.reservation_extractor.extract(stored)
                document = ReservationDocumentExtraction(
                    passenger_names=reservation.passenger_names,
                    reservations=[reservation],
                )
            else:
                if isinstance(runtime.reservation_extractor, ReservationExtractor):
                    document = await extractor(
                        stored,
                        reference_datetime=envelope.timestamp,
                        model_metadata=envelope.metadata,
                    )
                else:
                    document = await extractor(stored, reference_datetime=envelope.timestamp)
            photo["document"] = document.model_dump(mode="json")
            photo["segments"] = {}
            await checkpoint(runtime.coordinator, state)
        document = ReservationDocumentExtraction.model_validate(photo["document"])
        for segment_index, reservation in enumerate(
            document.reservations or [ReservationExtraction()]
        ):
            segment = photo["segments"].setdefault(str(segment_index), {})
            if "extraction" not in segment:
                reservation, observation, enrichment = await runtime._enrich_flight(reservation)
                segment.update(
                    extraction=reservation.model_dump(mode="json"),
                    observation=observation.model_dump(mode="json") if observation else None,
                    enrichment_status=enrichment,
                )
                await checkpoint(runtime.coordinator, state)
            if "result" not in segment:
                segment["result"] = await apply_segment(
                    runtime, envelope, message.id, index, stored, document, segment_index, segment
                )
                await checkpoint(runtime.coordinator, state)
        photo.pop("failed", None)

    failed = False
    for index, incoming in enumerate(envelope.attachments):
        try:
            await run(index, incoming)
        except InboxLeaseLost:
            raise
        except Exception:
            failed = True
            state["media"][str(index)]["failed"] = True
            await checkpoint(runtime.coordinator, state)
    if failed:
        raise RuntimeError("photo processing incomplete")
    state["media_done"] = True
    state["message_id"] = str(message.id)
    await checkpoint(runtime.coordinator, state)


async def apply_segment(
    runtime, envelope, message_id, index, stored, document, segment_index, segment
):
    return await runtime.coordinator.record_attachment_extraction(
        envelope,
        message_id,
        index,
        stored,
        ReservationExtraction.model_validate(segment["extraction"]),
        segment_index=segment_index,
        document_passenger_names=document.passenger_names,
        journey_origin_airport=document.journey_origin_airport,
        journey_destination_airport=document.journey_destination_airport,
        journey_starts_on=document.journey_starts_on,
        journey_ends_on=document.journey_ends_on,
        provider_observation=(
            FlightObservation.model_validate(segment["observation"])
            if segment["observation"]
            else None
        ),
        enrichment_status=segment["enrichment_status"],
    )


async def schedule(runtime, tenant_id):
    factory = runtime.coordinator.session_factory
    async with UnitOfWork(factory) as uow:
        candidates = list(
            await uow.session.scalars(
                select(PhotoBatch)
                .where(
                    PhotoBatch.tenant_id == tenant_id,
                    PhotoBatch.status == "open",
                    PhotoBatch.ready_at <= datetime.now(UTC),
                )
                .order_by(PhotoBatch.ready_at)
                .limit(50)
            )
        )
    for candidate in candidates:
        async with UnitOfWork(factory) as uow:
            await _lock(uow.session, candidate.batch_key)
            batch = await uow.session.scalar(
                select(PhotoBatch)
                .where(
                    PhotoBatch.tenant_id == tenant_id,
                    PhotoBatch.user_id == candidate.user_id,
                    PhotoBatch.id == candidate.id,
                )
                .with_for_update()
            )
            if batch.status != "open" or batch.ready_at > datetime.now(UTC):
                continue
            members = list(
                await uow.session.scalars(
                    select(InboundWork)
                    .where(
                        InboundWork.tenant_id == tenant_id,
                        InboundWork.user_id == batch.user_id,
                        InboundWork.id.in_([UUID(value) for value in batch.work_ids]),
                    )
                    .order_by(InboundWork.created_at, InboundWork.id)
                )
            )
            if len(members) != len(batch.work_ids) or not members:
                raise ValueError("photo batch membership is outside its owner scope")
            if any(member.status in {"pending", "running"} for member in members):
                continue
            sources = [IncomingEnvelope.model_validate(member.envelope) for member in members]
            source = sources[-1]
            source = source.model_copy(
                update={
                    "external_message_id": f"photo-batch:{batch.id}",
                    "attachments": [],
                    "text": "\n".join(item.text for item in sources if item.text),
                    "metadata": {**source.metadata, "channel_adapter": source.provider},
                }
            )
            latest_run_id = next(
                (
                    member.result.get("agent_run_id")
                    for member in reversed(members)
                    if member.result.get("agent_run_id")
                ),
                None,
            )
            uow.session.add(
                InboundWork(
                    id=uuid5(NAMESPACE_URL, f"vayca:photo-summary:{batch.id}"),
                    tenant_id=tenant_id,
                    user_id=batch.user_id,
                    provider=SUMMARY_PROVIDER,
                    webhook_id=str(batch.id),
                    envelope=source.model_dump(mode="json"),
                    thread_id=members[-1].thread_id,
                    status="pending",
                    stage="received",
                    attempts=0,
                    available_at=datetime.now(UTC),
                    created_at=batch.created_at,
                    result={
                        "batch_id": str(batch.id),
                        **({"agent_run_id": latest_run_id} if latest_run_id else {}),
                    },
                )
            )
            batch.status = "queued"


async def summarize(runtime, envelope):
    from .runtime import _attachment_reply

    state = await checkpoint(runtime.coordinator)
    run_id = state.get("agent_run_id")
    async with runtime.coordinator._unit_of_work() as uow:
        batch = await uow.session.scalar(
            select(PhotoBatch).where(
                PhotoBatch.id == UUID(state["batch_id"]),
                PhotoBatch.tenant_id == envelope.tenant_id,
                PhotoBatch.user_id == envelope.user_id,
            )
        )
        members = list(
            await uow.session.scalars(
                select(InboundWork)
                .where(
                    InboundWork.tenant_id == envelope.tenant_id,
                    InboundWork.user_id == envelope.user_id,
                    InboundWork.id.in_([UUID(value) for value in batch.work_ids]),
                )
                .order_by(InboundWork.created_at, InboundWork.id)
            )
        )
        if len(members) != len(batch.work_ids):
            raise ValueError("photo batch membership is outside its owner scope")
    if "summary_text" not in state:
        extractions, trip_ids = [], []
        source_message_ids = [UUID(str(member.result["message_id"])) for member in members]
        run_ids = []
        total = unreadable = unresolved = 0
        for member in members:
            source = IncomingEnvelope.model_validate(member.envelope)
            if member.result.get("agent_run_id"):
                run_ids.append(str(member.result["agent_run_id"]))
            total += len(source.attachments)
            for index in range(len(source.attachments)):
                photo = member.result.get("media", {}).get(str(index), {})
                segments = photo.get("segments", {})
                if (
                    not segments
                    or any("result" not in segment for segment in segments.values())
                    or not any(
                        segment.get("extraction", {}).get("kind") for segment in segments.values()
                    )
                ):
                    unreadable += 1
                for segment_index, segment in segments.items():
                    if "result" not in segment:
                        continue
                    extraction = ReservationExtraction.model_validate(segment["extraction"])
                    result = segment["result"]
                    if extraction.kind is TripItemKind.FLIGHT and not result.get("trip_id"):
                        result = await apply_segment(
                            runtime,
                            source,
                            UUID(member.result["message_id"]),
                            index,
                            MessageAttachment.model_validate(photo["stored"]),
                            ReservationDocumentExtraction.model_validate(photo["document"]),
                            int(segment_index),
                            segment,
                        )
                    extractions.append(extraction)
                    if result.get("trip_id"):
                        if result["trip_id"] not in trip_ids:
                            trip_ids.append(result["trip_id"])
                    elif extraction.kind is TripItemKind.FLIGHT and not result.get("ignored"):
                        unresolved += 1
        question = await runtime.coordinator.pending_trip_question(
            envelope,
            message_ids=source_message_ids,
            activate=True,
        )
        cards = []
        for trip_id in trip_ids:
            trip = await runtime.coordinator.get_trip(
                envelope.tenant_id, envelope.user_id, UUID(trip_id)
            )
            cards.append(_attachment_reply([], trip=trip))
        reply = "\n\n".join(cards) or _attachment_reply(
            extractions,
            assignment_pending=bool(question),
        )
        if len(reply) > 3000:
            reply = reply[:3000].rsplit("\n", 1)[0] + (
                "\n… Ask me to show your itinerary for all flight details."
            )
        if question:
            reply += "\n\n" + question
        else:
            prompt = await runtime.coordinator.home_base_prompt(
                envelope, source_id=envelope.external_message_id
            )
            if prompt:
                reply += "\n\n" + prompt
        reply += f"\n\nPhotos received: {total}"
        if unreadable or unresolved:
            reply += (
                f"\nNeeds attention: {unreadable} unreadable photo(s), "
                f"{unresolved} unlinked flight(s). Send a clearer image or its date."
            )
        state["summary_text"] = reply
        state["agent_run_ids"] = sorted(set(run_ids))
        await checkpoint(runtime.coordinator, state)
    await runtime.coordinator.send_message_text(envelope, state["summary_text"])
    finish_run = getattr(runtime.coordinator, "finish_agent_run", None)
    if callable(finish_run):
        ids = state.get("agent_run_ids") or ([run_id] if run_id else [])
        for value in ids:
            await finish_run(
                envelope,
                UUID(str(value)),
                status="completed",
                text=state["summary_text"],
            )
