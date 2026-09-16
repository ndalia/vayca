"""Explicit, source-bound personal memory. No inferred preference writes."""

import hashlib
import re
from datetime import UTC, datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import delete, select

from vayca_agent.db.models import Preference

from .trip_intake import home_airport


async def save_memory(repo, envelope, key, value, *, evidence=None):
    await repo.set_preference(
        envelope.tenant_id,
        user_id=envelope.user_id,
        preference_key=key,
        value={
            "text": value,
            "confirmed": True,
            "source_message_id": str(envelope.envelope_id),
            "source_external_message_id": str(envelope.external_message_id),
            "source_provider": envelope.provider,
            "confirmed_at": envelope.timestamp.isoformat(),
            **({"learning_evidence": evidence} if evidence else {}),
        },
        source="user_explicit",
    )
    await repo.create_audit_log(
        envelope.tenant_id,
        actor_user_id=envelope.user_id,
        event_type="agent.memory_saved",
        entity_type="message",
        entity_id=envelope.envelope_id,
        details={"memory_key": key},
    )


async def memory_reply(repo, envelope, conversation):
    text = re.sub(r"^actually,?\s+", "", envelope.text.strip().rstrip(".!?"), flags=re.I)
    normalized = text.casefold()
    scope = (Preference.tenant_id == envelope.tenant_id, Preference.user_id == envelope.user_id)
    clicked = envelope.metadata.get("interactive_reply_id", "")
    pending = conversation.metadata_json.get("pending_memory")
    if isinstance(clicked, str) and clicked.startswith("vayca:memory:"):
        parts = clicked.split(":")
        if (
            len(parts) != 4
            or not pending
            or parts[2] != pending["id"]
            or parts[3] not in {"yes", "no"}
            or datetime.fromisoformat(pending["expires_at"]) < datetime.now(UTC)
        ):
            return "That memory option has expired. Tell me your preference again."
        conversation.metadata_json = {**conversation.metadata_json, "pending_memory": None}
        if parts[3] == "no":
            await repo.create_audit_log(
                envelope.tenant_id,
                actor_user_id=envelope.user_id,
                event_type="agent.memory_rejected",
                entity_type="message",
                entity_id=envelope.envelope_id,
                details={"memory_key": pending["key"]},
            )
            return "Okay, I won't save that preference."
        await save_memory(repo, envelope, pending["key"], pending["value"], evidence=pending)
        return f"Saved your {pending['key'].replace('_', ' ')}: {pending['value']}."
    if normalized in {
        "what do you remember about me",
        "show my memory",
        "show my preferences",
        "what are my preferences",
    }:
        rows = (
            (
                await repo.session.execute(
                    select(Preference).where(*scope).order_by(Preference.preference_key).limit(21)
                )
            )
            .scalars()
            .all()
        )
        lines = [
            f"• {_label(row.preference_key)}: {row.value['text']}"
            for row in rows[:20]
            if row.source == "user_explicit" and row.value.get("text")
        ]
        user = await repo.get_user(envelope.tenant_id, envelope.user_id)
        if (
            user.home_airport
            and conversation.metadata_json.get("home_base_confirmed")
            and not any(row.preference_key == "home_airport" for row in rows)
        ):
            lines.insert(0, f"• Home airport: {user.home_airport}")
        return (
            (
                "Your saved personal preferences:\n" + "\n".join(lines)
                if lines
                else "I haven't saved personal preferences for you yet."
            )
            + ("\nShowing the first 20 preferences." if len(rows) > 20 else "")
            + "\nYour trips and original messages are stored separately."
        )
    preference_names = (
        "seat preference|home airport|quiet hours|connection preference|flight time preference"
    )
    forget = re.fullmatch(rf"forget (?:my )?({preference_names})", normalized)
    note_forget = re.fullmatch(r"forget that (.+)", text, re.I)
    if forget or note_forget:
        conversation.metadata_json = {**conversation.metadata_json, "pending_memory": None}
        key = forget[1].replace(" ", "_") if forget else _note_key(note_forget[1])
        result = await repo.session.execute(
            delete(Preference).where(*scope, Preference.preference_key == key)
        )
        if key == "home_airport":
            user = await repo.get_user(envelope.tenant_id, envelope.user_id)
            user.home_airport = None
            conversation.metadata_json = {
                **conversation.metadata_json,
                "home_base_confirmed": False,
            }
        return (
            "Removed that saved preference."
            if result.rowcount or key == "home_airport"
            else "I couldn't find that saved preference."
        ) + " Original messages and photos were not deleted."
    key = value = None
    specific = re.fullmatch(rf"what (?:is|are) my ({preference_names})", normalized)
    if specific:
        key = specific[1].replace(" ", "_")
        row = await repo.get_preference(
            envelope.tenant_id, user_id=envelope.user_id, preference_key=key
        )
        if row and row.value.get("text"):
            return f"Your saved {specific[1]}: {row.value['text']}."
        if key == "home_airport" and conversation.metadata_json.get("home_base_confirmed"):
            user = await repo.get_user(envelope.tenant_id, envelope.user_id)
            if user.home_airport:
                return f"Your home airport is {user.home_airport}."
        return f"You haven't told me your {specific[1]} yet."
    seat = re.fullmatch(
        r"(?:remember(?: that)? )?(?:i prefer|my seat preference is|"
        r"(?:set|change) my seat preference to) (?:an? )?(aisle|window|middle)(?: seats?)?",
        text,
        re.I,
    )
    home = re.fullmatch(
        r"(?:remember(?: that)? )?(?:(?:my )?home(?: base| airport)?(?: is)?|"
        r"(?:change|set|update) my home"
        r"(?: base| airport)?(?: to)?) ([a-z]{3})",
        text,
        re.I,
    )
    quiet = re.fullmatch(
        r"(?:set|change) my quiet hours to (\d{2}:\d{2})[-–](\d{2}:\d{2}) (\S+)", text, re.I
    )
    note = re.fullmatch(r"remember that (.+)", text, re.I)
    if seat:
        key, value = "seat_preference", seat[1].casefold()
    elif home:
        value = home_airport(home[1].upper())
        if value is None:
            return "Please use a valid three-letter home airport code."
        key = "home_airport"
        user = await repo.get_user(envelope.tenant_id, envelope.user_id)
        user.home_airport = value
        conversation.metadata_json = {
            **conversation.metadata_json,
            "home_base_confirmed": True,
            "home_base_asked": True,
            "awaiting_home_base": False,
        }
    elif quiet:
        from datetime import time

        try:
            time.fromisoformat(quiet[1])
            time.fromisoformat(quiet[2])
            ZoneInfo(quiet[3])
        except (ValueError, ZoneInfoNotFoundError):
            return "Use valid times and a timezone, e.g. 22:00-07:00 America/Los_Angeles."
        key, value = "quiet_hours", f"{quiet[1]}–{quiet[2]} {quiet[3]}"
    elif note:
        if len(note[1]) > 500:
            return "Please keep each remembered note under 500 characters."
        key, value = _note_key(note[1]), note[1]
    elif normalized.startswith(
        ("remember", "forget", "set my quiet hours", "change my quiet hours")
    ):
        return (
            "Try “I prefer aisle seats”, “home SFO”, “remember that I avoid tight connections”, "
            "or “forget my seat preference”. Quiet hours need times and a timezone."
        )
    if key:
        conversation.metadata_json = {**conversation.metadata_json, "pending_memory": None}
        await save_memory(repo, envelope, key, value)
        return f"Saved {value}." + (
            " Quiet hours apply to opted-in flight alerts; saving them does not enable reminders."
            if key == "quiet_hours"
            else ""
        )
    return None


def _note_key(text):
    return "note_" + hashlib.sha256(" ".join(text.casefold().split()).encode()).hexdigest()[:16]


def _label(key):
    return "Note" if key.startswith("note_") else key.replace("_", " ")
