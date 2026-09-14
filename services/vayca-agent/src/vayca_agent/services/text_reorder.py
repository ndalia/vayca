"""Text reorder proposals use the editor's transaction, validation, and undo path."""

import re
from datetime import UTC, date, datetime, timedelta
from uuid import UUID, uuid4

from .outbox import queue_reply
from .plans import PlanReorder, PlanUndo, agenda, reorder_plans, undo_plans

_MOVE_RELATION = re.compile(r"^(?:move|put|place)\s+(.+?)\s+(before|after)\s+(.+?)[.!]?$", re.I)
_MOVE_TO = re.compile(
    r"^(?:move|put|place)\s+(.+?)\s+to\s+(tomorrow|\d{4}-\d{2}-\d{2})[.!]?$",
    re.I,
)
_ITEM_DAY = re.compile(r"^(.+?)\s+on\s+(\d{4}-\d{2}-\d{2})$", re.I)


def _parse_day(value):
    try:
        return date.fromisoformat(str(value))
    except (TypeError, ValueError, OverflowError):
        return None


def _item_day(item):
    starts_local = item.get("starts_local")
    if not isinstance(starts_local, str) or not starts_local:
        return None
    return _parse_day(starts_local.split("T", 1)[0])


def _parse_uuid(value):
    try:
        return UUID(str(value))
    except (TypeError, ValueError, AttributeError):
        return None


def _active_trip_id(metadata, state):
    return _parse_uuid(metadata.get("active_trip_id") or (state or {}).get("active_trip_id"))


def _pending_is_live(pending):
    if not isinstance(pending, dict):
        return False
    try:
        expires_at = datetime.fromisoformat(str(pending["expires_at"]).replace("Z", "+00:00"))
    except (KeyError, TypeError, ValueError, OverflowError):
        return False
    if expires_at.tzinfo is None:
        return False
    return expires_at > datetime.now(UTC)


def matching_items(items, phrase):
    phrase = str(phrase or "").strip()
    day = None
    day_match = _ITEM_DAY.fullmatch(phrase)
    if day_match:
        day = _parse_day(day_match.group(2))
        if day is None:
            return []
        phrase = day_match.group(1)
    name = phrase.casefold()
    name = re.sub(r"^(?:the|my)\s+", "", name).strip()
    return [
        item
        for item in items
        if name
        and name in str(item.get("title") or "").casefold()
        and (day is None or _item_day(item) == day)
    ]


async def reorder_reply(coordinator, envelope, state):
    text = envelope.text.strip()
    relation_match = _MOVE_RELATION.fullmatch(text)
    to_match = _MOVE_TO.fullmatch(text)
    match = relation_match or to_match
    clicked = str(envelope.metadata.get("interactive_reply_id") or "")
    command = text.casefold()
    if (
        not match
        and not clicked.startswith("vayca:reorder:")
        and command
        not in {
            "confirm reorder",
            "cancel reorder",
            "undo last reorder",
        }
    ):
        return None
    async with coordinator._unit_of_work() as uow:
        repo = uow.repository
        conversation = await repo.find_conversation_by_thread(
            envelope.tenant_id,
            owner_user_id=envelope.user_id,
            provider=envelope.provider,
            channel=envelope.channel,
            external_thread_id=envelope.external_thread_id,
        )
        if conversation is None or conversation.owner_user_id != envelope.user_id:
            return None
        await repo.session.refresh(conversation, with_for_update=True)
        metadata = dict(conversation.metadata_json or {})
        pending = metadata.get("pending_reorder")

        async def reply(message, choices=None):
            return await queue_reply(coordinator, repo, envelope, message, choices=choices)

        async def validated_write(operation_factory):
            transaction = await repo.session.begin_nested()
            try:
                result = await operation_factory()
            except ValueError as exc:
                await transaction.rollback()
                await repo.session.refresh(conversation)
                return None, str(exc)
            await transaction.commit()
            return result, None

        if command == "undo last reorder":
            recent = metadata.get("recent_reorder")
            if not isinstance(recent, dict):
                return await reply("There is no recent reorder to undo in this conversation.")
            recent_trip_id = _parse_uuid(recent.get("trip_id"))
            if recent_trip_id is None:
                return await reply("That reorder history is no longer available to undo.")
            active_trip_id = _active_trip_id(metadata, state)
            if active_trip_id != recent_trip_id:
                return await reply(
                    "That reorder belongs to a different active trip. "
                    "Open that trip before undoing it."
                )
            try:
                undo = PlanUndo(
                    snapshot_id=UUID(str(recent["snapshot_id"])),
                    expected_revision=recent["revision"],
                    request_id=uuid4(),
                    trip_id=recent_trip_id,
                    actor_user_id=envelope.user_id,
                )
            except (KeyError, TypeError, ValueError):
                return await reply("That reorder history is no longer available to undo.")
            _, error = await validated_write(
                lambda: undo_plans(
                    repo,
                    envelope.tenant_id,
                    envelope.user_id,
                    recent_trip_id,
                    undo,
                )
            )
            if error:
                return await reply(error)
            conversation.metadata_json = {**metadata, "recent_reorder": None}
            return await reply("Undone. The previous itinerary order and times are restored.")

        if not match:
            parts = clicked.split(":")
            action = parts[-1] if clicked else "save" if command == "confirm reorder" else "discard"
            pending_id = str(pending.get("id") or "") if isinstance(pending, dict) else ""
            if (
                not isinstance(pending, dict)
                or (clicked and (len(parts) != 4 or parts[2] != pending_id))
                or not _pending_is_live(pending)
            ):
                return await reply("That reorder proposal expired. Ask for the change again.")
            if action not in {"save", "discard"}:
                return await reply("Choose Confirm reorder or Discard.")
            if action == "discard":
                conversation.metadata_json = {**metadata, "pending_reorder": None}
                return await reply("Discarded. Your itinerary has not changed.")
            pending_trip_id = _parse_uuid(pending.get("trip_id"))
            active_trip_id = _active_trip_id(metadata, state)
            if pending_trip_id is None or active_trip_id != pending_trip_id:
                return await reply(
                    "That reorder belongs to a different active trip. "
                    "Open that trip before confirming it."
                )
            try:
                operation = PlanReorder.model_validate(pending["operation"])
            except (KeyError, TypeError, ValueError):
                return await reply(
                    "That reorder proposal is no longer valid. Ask for the change again."
                )
            conversation.metadata_json = {**metadata, "pending_reorder": None}
            result, error = await validated_write(
                lambda: reorder_plans(
                    repo,
                    envelope.tenant_id,
                    envelope.user_id,
                    pending_trip_id,
                    operation,
                )
            )
            if error:
                return await reply(error)
            conversation.metadata_json = {
                **conversation.metadata_json,
                "recent_reorder": {
                    "trip_id": pending["trip_id"],
                    "snapshot_id": result["change"]["snapshot_id"],
                    "revision": result["trip"]["revision"],
                },
            }
            return await reply(
                "Reordered and recalculated. Fixed commitments were preserved. "
                "Refresh your itinerary to see the saved revision, or say ‘undo last reorder’."
            )

        trip_id = _active_trip_id(metadata, state)
        if trip_id is None:
            return await reply("Which trip should I reorder? Open or select that trip first.")
        view = await agenda(repo, envelope.tenant_id, envelope.user_id, trip_id)
        source = matching_items(view["items"], match[1])
        target = matching_items(view["items"], relation_match[3]) if relation_match else []
        if len(source) != 1 or (relation_match and len(target) != 1):
            return await reply(
                "I need one exact item on each side. Use its title and, if repeated, "
                "‘on YYYY-MM-DD’—for example ‘Move lunch on 2026-10-10 before the museum’. "
                "Nothing changed."
            )
        source = source[0]
        target = target[0] if relation_match else None
        source_day = _item_day(source)
        source_id = _parse_uuid(source.get("id"))
        if not source.get("editable") or source_id is None or source_day is None:
            return await reply("Choose a scheduled, editable item. Nothing changed.")
        target_day = source_day
        move_item_id = None
        if relation_match:
            target_id = _parse_uuid(target.get("id"))
            if source_id == target_id:
                return await reply(
                    "Choose a scheduled, editable item and a different target. Nothing changed."
                )
            target_day = _item_day(target)
            if target_day is None:
                return await reply("Choose a scheduled target. Nothing changed.")
            target_items = [item for item in view["items"] if _item_day(item) == target_day]
            if target_day != source_day:
                move_item_id = source_id
                ids = [item["id"] for item in target_items]
                insert_at = ids.index(target["id"]) + (relation_match[2].casefold() == "after")
                ids.insert(insert_at, str(source_id))
            else:
                ids = [item["id"] for item in target_items]
                ids.remove(str(source_id))
                ids.insert(
                    ids.index(target["id"]) + (relation_match[2].casefold() == "after"),
                    str(source_id),
                )
        else:
            requested_day = to_match[2].casefold()
            target_day = (
                source_day + timedelta(days=1)
                if requested_day == "tomorrow"
                else _parse_day(requested_day)
            )
            if target_day is None:
                return await reply("Use a real target date in YYYY-MM-DD format. Nothing changed.")
            if target_day == source_day:
                return await reply("Choose a different target day. Nothing changed.")
            move_item_id = source_id
            target_items = [item for item in view["items"] if _item_day(item) == target_day]
            ids = [item["id"] for item in target_items] + [str(source_id)]
        operation = PlanReorder(
            day=source_day,
            item_ids=ids,
            expected_revision=view["trip"]["revision"],
            request_id=uuid4(),
            recalculate=True,
            move_item_id=move_item_id,
            target_day=target_day if move_item_id is not None else None,
            trip_id=trip_id,
            actor_user_id=envelope.user_id,
            access_id=view["trip"]["access_id"],
            access_mode=view["trip"]["access_mode"],
        )
        # Preview in a savepoint using the exact write validator; no draft approval is implied.
        transaction = await repo.session.begin_nested()
        try:
            preview = await reorder_plans(
                repo, envelope.tenant_id, envelope.user_id, trip_id, operation
            )
        except ValueError as exc:
            await transaction.rollback()
            await repo.session.refresh(conversation)
            return await reply(str(exc))
        await transaction.rollback()
        await repo.session.refresh(conversation)
        pending = {
            "id": str(uuid4()),
            "trip_id": str(trip_id),
            "operation": operation.model_dump(mode="json"),
            "expires_at": (datetime.now(UTC) + timedelta(hours=2)).isoformat(),
        }
        conversation.metadata_json = {**metadata, "pending_reorder": pending}
        times = [
            f"• {item['title']} · {item['starts_local']}"
            for item in preview["items"]
            if _item_day(item) == target_day
        ]
        return await reply(
            f"Review the recalculated day ({target_day.isoformat()}):\n"
            + "\n".join(times)
            + "\nSave this order? Nothing has changed yet.",
            choices=[
                {"id": f"vayca:reorder:{pending['id']}:save", "title": "Confirm reorder"},
                {"id": f"vayca:reorder:{pending['id']}:discard", "title": "Discard"},
            ],
        )
