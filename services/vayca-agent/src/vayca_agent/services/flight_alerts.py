"""Transition-based flight alerts queued through the durable outbox."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import select

from vayca_agent.db.models import (
    ChannelIdentity,
    Conversation,
    Message,
    MonitoringSubscription,
    OutboundDelivery,
    Trip,
    TripItem,
)
from vayca_agent.db.repositories import Repository
from vayca_agent.db.session import UnitOfWork
from vayca_agent.domain.enums import Channel, TripItemKind
from vayca_agent.domain.messages import OutboundMessage
from vayca_agent.domain.providers import FlightObservation
from vayca_agent.services.alert_timing import schedule_alert_available_at
from vayca_agent.services.outbox import enqueue
from vayca_agent.workers.monitor import MonitorChange, _freshness_rejection


@dataclass(frozen=True, slots=True)
class FlightAlert:
    """A safe, user-facing change that is worth delivering."""

    event_type: str
    text: str
    details: Mapping[str, Any]


async def live_flight_states(
    repo: Repository,
    tenant_id: UUID,
    trip_id: UUID,
    *,
    now: datetime | None = None,
) -> list[dict[str, Any]]:
    """Return fresh, trip-owned monitor state without exposing provider payloads."""

    subscriptions = list(
        await repo.session.scalars(
            select(MonitoringSubscription)
            .where(
                MonitoringSubscription.tenant_id == tenant_id,
                MonitoringSubscription.trip_id == trip_id,
                MonitoringSubscription.status == "active",
            )
            .order_by(MonitoringSubscription.created_at, MonitoringSubscription.id)
        )
    )
    candidates: list[tuple[MonitoringSubscription, UUID]] = []
    item_ids: set[UUID] = set()
    for subscription in subscriptions:
        raw_item_id = (subscription.metadata_json or {}).get("trip_item_id")
        try:
            item_id = UUID(str(raw_item_id))
        except (TypeError, ValueError):
            continue
        candidates.append((subscription, item_id))
        item_ids.add(item_id)
    if not candidates:
        return []

    owned_item_ids = set(
        await repo.session.scalars(
            select(TripItem.id).where(
                TripItem.tenant_id == tenant_id,
                TripItem.trip_id == trip_id,
                TripItem.kind == TripItemKind.FLIGHT,
                TripItem.id.in_(item_ids),
            )
        )
    )
    observed_at = now or datetime.now(UTC)
    states: list[dict[str, Any]] = []
    for subscription, item_id in candidates:
        if item_id not in owned_item_ids:
            continue
        state: dict[str, Any] = {
            "trip_item_id": str(item_id),
            "status": "unknown",
            "evidence": "unavailable",
        }
        if subscription.last_state_observed_at is not None:
            state["checked_at"] = subscription.last_state_observed_at.isoformat()
        payload = subscription.last_state_payload
        if isinstance(payload, Mapping):
            try:
                observation = FlightObservation.model_validate(payload)
            except ValueError:
                state["evidence"] = "invalid"
            else:
                if _flight_number(observation.flight_number) != _flight_number(
                    subscription.subject.partition("#")[0]
                ):
                    state["evidence"] = "invalid"
                    state["reason"] = "flight_identity_mismatch"
                else:
                    rejection = _freshness_rejection(observation, None, observed_at)
                    if rejection:
                        state["evidence"] = "stale"
                        state["reason"] = rejection
                    else:
                        state.update(
                            {
                                "flight_number": observation.flight_number,
                                "status": (
                                    "cancelled"
                                    if observation.cancelled
                                    else "diverted"
                                    if observation.diverted
                                    else _status(observation)
                                ),
                                "evidence": "fresh",
                                "observed_at": observation.observed_at.isoformat(),
                            }
                        )
                        for field in (
                            "delay_minutes",
                            "departure_gate",
                            "departure_terminal",
                            "arrival_gate",
                            "arrival_terminal",
                        ):
                            value = getattr(observation, field)
                            if value is not None:
                                state[field] = value
        states.append(state)
    return states


def flight_alert_for_change(change: MonitorChange) -> FlightAlert | None:
    """Return one alert for a material transition, never for an initial snapshot."""

    current = change.observation
    previous = change.previous_payload
    if not change.changed or current is None or not previous:
        return None

    label = current.flight_number
    previous_cancelled = _cancelled(previous)
    current_cancelled = _cancelled(current)
    previous_diverted = _diverted(previous)
    current_diverted = _diverted(current)
    if (current_cancelled and not previous_cancelled) or (
        current_diverted and not previous_diverted
    ):
        event_type = "diverted" if current_diverted else "cancelled"
        verb = "diverted" if current_diverted else "cancelled"
        return FlightAlert(
            event_type=event_type,
            text=(
                f"Vayca alert: flight {label} is {verb}. Check your itinerary "
                "before heading to the airport."
            ),
            details={"status": _status(current)},
        )

    current_delay = _delay(current)
    previous_delay = _delay(previous)
    if current_delay is not None and current_delay >= 15:
        if previous_delay is None or previous_delay < 15 or current_delay > previous_delay:
            return FlightAlert(
                event_type="delay",
                text=f"Vayca alert: flight {label} is now delayed about {current_delay} minutes.",
                details={"delay_minutes": current_delay},
            )
    if _status(current) == "delayed" and _status(previous) != "delayed":
        return FlightAlert(
            event_type="delay",
            text=(
                f"Vayca alert: flight {label} is now marked delayed. "
                "Check the latest timing before leaving."
            ),
            details={"status": _status(current)},
        )

    for field, label_text in (
        ("departure_gate", "departure gate"),
        ("departure_terminal", "departure terminal"),
        ("arrival_gate", "arrival gate"),
        ("arrival_terminal", "arrival terminal"),
    ):
        old_value = _text(previous.get(field))
        new_value = _text(getattr(current, field))
        if old_value and new_value and old_value != new_value:
            return FlightAlert(
                event_type=field.removeprefix("departure_").removeprefix("arrival_"),
                text=(
                    f"Vayca alert: flight {label} {label_text} changed from "
                    f"{old_value} to {new_value}."
                ),
                details={"field": field, "previous": old_value, "current": new_value},
            )
    return None


class FlightAlertNotifier:
    """Queue opted-in WhatsApp alerts without sending from the monitor."""

    def __init__(self, session_factory: Any) -> None:
        self.session_factory = session_factory

    async def notify(self, change: MonitorChange, repo: Repository | None = None) -> bool:
        """Queue an alert, reusing the monitor transaction when one is active."""

        alert = flight_alert_for_change(change)
        if alert is None:
            return False

        if repo is not None:
            return await self._notify(repo, change, alert)
        async with UnitOfWork(self.session_factory) as uow:
            if uow.repository is None:
                raise RuntimeError("unit of work has not been entered")
            return await self._notify(uow.repository, change, alert)

    async def _notify(self, repo: Repository, change: MonitorChange, alert: FlightAlert) -> bool:
        session = repo.session
        subscription = await session.scalar(
            select(MonitoringSubscription)
            .where(
                MonitoringSubscription.tenant_id == change.tenant_id,
                MonitoringSubscription.id == change.subscription_id,
            )
            .with_for_update()
        )
        if subscription is None or subscription.user_id is None or subscription.status != "active":
            return False
        identity = await _alert_recipient(repo, subscription)
        if identity is None:
            return False
        preference = await repo.get_preference(
            change.tenant_id, user_id=subscription.user_id, preference_key="quiet_hours"
        )
        quiet_hours_text = None
        if preference is not None:
            if not isinstance(preference.value, Mapping) or not isinstance(
                preference.value.get("text"), str
            ):
                raise ValueError("quiet_hours preference must contain text")
            quiet_hours_text = preference.value["text"]
        available_at = schedule_alert_available_at(
            event_type=alert.event_type,
            quiet_hours_text=quiet_hours_text,
            last_delay_alert_available_at=(
                subscription.metadata_json.get("last_delay_alert_available_at")
                if alert.event_type == "delay"
                else None
            ),
            now=datetime.now(UTC),
        )
        transition = change.state_sequence or change.fingerprint
        key = f"flight-alert:{change.subscription_id}:{transition}"
        delivery, inserted = await enqueue(
            repo,
            "whatsapp",
            OutboundMessage(
                tenant_id=change.tenant_id,
                channel=Channel.WHATSAPP,
                recipient=identity.external_identity,
                text=alert.text,
                metadata={
                    "idempotency_key": key,
                    "alert_type": alert.event_type,
                    "subscription_id": str(change.subscription_id),
                    "fingerprint": change.fingerprint,
                    "flight_alert_version": 1,
                    "state_sequence": change.state_sequence,
                    "subject": subscription.subject,
                    "trip_id": str(subscription.trip_id) if subscription.trip_id else None,
                    "trip_item_id": subscription.metadata_json.get("trip_item_id"),
                },
            ),
            key=key,
            user_id=subscription.user_id,
        )
        if inserted:
            delivery.available_at = available_at
            if alert.event_type == "delay":
                subscription.metadata_json = {
                    **subscription.metadata_json,
                    "last_delay_alert_available_at": available_at.isoformat(),
                }
            await repo.create_audit_log(
                change.tenant_id,
                event_type="agent.flight_alert_queued",
                entity_type="monitoring_subscription",
                entity_id=change.subscription_id,
                actor_user_id=subscription.user_id,
                details={
                    "alert_type": alert.event_type,
                    "fingerprint": change.fingerprint,
                    "status": change.status,
                },
            )
        return inserted


async def _alert_recipient(repo: Repository, subscription: MonitoringSubscription):
    """Shared queue/send relevance policy; caller holds the subscription lock."""
    session, tenant_id = repo.session, subscription.tenant_id
    if subscription.user_id is None or subscription.status != "active":
        return None
    if subscription.trip_id is not None:
        trip = await session.scalar(
            select(Trip)
            .where(
                Trip.tenant_id == tenant_id,
                Trip.id == subscription.trip_id,
                Trip.owner_user_id == subscription.user_id,
            )
            .with_for_update()
        )
        if trip is None:
            return None
        try:
            item_id = UUID(str(subscription.metadata_json.get("trip_item_id", "")))
        except ValueError:
            return None
        item = await session.scalar(
            select(TripItem)
            .where(
                TripItem.tenant_id == tenant_id,
                TripItem.trip_id == trip.id,
                TripItem.id == item_id,
                TripItem.kind == TripItemKind.FLIGHT,
            )
            .with_for_update()
        )
        if item is None or _flight_number(item.external_id) != _flight_number(
            subscription.subject.partition("#")[0]
        ):
            return None
    conversation = await session.scalar(
        select(Conversation)
        .where(
            Conversation.tenant_id == tenant_id,
            Conversation.owner_user_id == subscription.user_id,
            Conversation.provider == "whatsapp",
            Conversation.channel == Channel.WHATSAPP,
        )
        .order_by(Conversation.updated_at.desc())
        .limit(1)
        .with_for_update()
    )
    if (
        conversation is None
        or conversation.metadata_json.get("reminder_delivery_enabled") is not True
    ):
        return None
    return await session.scalar(
        select(ChannelIdentity)
        .where(
            ChannelIdentity.tenant_id == tenant_id,
            ChannelIdentity.provider == "whatsapp",
            ChannelIdentity.channel == Channel.WHATSAPP,
            ChannelIdentity.user_id == subscription.user_id,
        )
        .limit(1)
        .with_for_update()
    )


def _is_flight_alert(message: Mapping[str, Any]) -> bool:
    metadata = message.get("metadata", {})
    return bool(
        metadata.get("flight_alert_version")
        or str(metadata.get("idempotency_key", "")).startswith("flight-alert:")
    )


async def lock_delivery_subscription(repo: Repository, tenant_id: UUID, delivery_id: UUID):
    """Preserve monitor's subscription-before-outbox lock order."""
    message = await repo.session.scalar(
        select(OutboundDelivery.message).where(
            OutboundDelivery.tenant_id == tenant_id,
            OutboundDelivery.id == delivery_id,
        )
    )
    if not message or not _is_flight_alert(message):
        return None
    try:
        subscription_id = UUID(str(message["metadata"].get("subscription_id")))
    except ValueError:
        return None
    return await repo.session.scalar(
        select(MonitoringSubscription)
        .where(
            MonitoringSubscription.tenant_id == tenant_id,
            MonitoringSubscription.id == subscription_id,
        )
        .with_for_update()
    )


async def flight_delivery_error(
    repo: Repository, row: OutboundDelivery, subscription
) -> str | None:
    """Authorize at the sending claim; never retain locks across provider I/O."""
    if not _is_flight_alert(row.message):
        return None
    metadata = row.message["metadata"]
    if metadata.get("flight_alert_version") != 1 or not isinstance(
        metadata.get("state_sequence"), int
    ):
        return "FLIGHT_ALERT_INVALID_EVIDENCE"
    if (
        subscription is None
        or str(subscription.id) != metadata.get("subscription_id")
        or subscription.user_id != row.user_id
        or row.user_id is None
        or row.message.get("tenant_id") != str(row.tenant_id)
        or row.provider != "whatsapp"
        or row.message.get("channel") != "whatsapp"
        or metadata.get("subject") != subscription.subject
        or metadata.get("trip_id") != (str(subscription.trip_id) if subscription.trip_id else None)
        or metadata.get("trip_item_id") != subscription.metadata_json.get("trip_item_id")
    ):
        return "FLIGHT_ALERT_NO_LONGER_RELEVANT"
    identity = await _alert_recipient(repo, subscription)
    if identity is None or identity.external_identity != row.message.get("recipient"):
        return "FLIGHT_ALERT_NO_LONGER_RELEVANT"
    if (
        metadata["state_sequence"] != subscription.last_state_sequence
        or metadata.get("fingerprint") != subscription.last_state_fingerprint
    ):
        return "FLIGHT_ALERT_SUPERSEDED"
    try:
        observation = FlightObservation.model_validate(subscription.last_state_payload)
    except ValueError:
        return "FLIGHT_ALERT_INVALID_EVIDENCE"
    if _flight_number(observation.flight_number) != _flight_number(
        subscription.subject.partition("#")[0]
    ):
        return "FLIGHT_ALERT_INVALID_EVIDENCE"
    # Scope locks can wait; age evidence after those waits, not before them.
    rejection = _freshness_rejection(observation, None, datetime.now(UTC))
    if rejection:
        return f"FLIGHT_ALERT_{rejection.upper()}"
    # The adapter has no approved-template path. Never silently send one as text.
    if "whatsapp_template" in metadata:
        return "FLIGHT_ALERT_WHATSAPP_TEMPLATE_UNVERIFIED"
    now = datetime.now(UTC)
    recipient = identity.external_identity.removeprefix("+")
    inbound_at = await repo.session.scalar(
        select(Message.occurred_at)
        .join(Conversation, Conversation.id == Message.conversation_id)
        .where(
            Message.tenant_id == row.tenant_id,
            Conversation.tenant_id == row.tenant_id,
            Conversation.owner_user_id == row.user_id,
            Conversation.channel_identity_id == identity.id,
            Conversation.provider == "whatsapp",
            Conversation.channel == Channel.WHATSAPP,
            Message.provider == "whatsapp",
            Message.channel == Channel.WHATSAPP,
            Message.direction == "inbound",
            Message.sender_user_id == row.user_id,
            Message.sender.in_((recipient, f"+{recipient}")),
            Message.occurred_at <= now,
        )
        .order_by(Message.occurred_at.desc())
        .limit(1)
    )
    if inbound_at is None or datetime.now(UTC) - inbound_at >= timedelta(hours=24):
        return "FLIGHT_ALERT_WHATSAPP_TEMPLATE_REQUIRED"
    return None


def _status(value: FlightObservation | Mapping[str, Any]) -> str:
    raw = value.status if isinstance(value, FlightObservation) else value.get("status")
    return str(raw or "").casefold().replace("_", " ").strip()


def _cancelled(value: FlightObservation | Mapping[str, Any]) -> bool:
    raw = value.cancelled if isinstance(value, FlightObservation) else value.get("cancelled")
    return bool(raw) or "cancel" in _status(value)


def _diverted(value: FlightObservation | Mapping[str, Any]) -> bool:
    raw = value.diverted if isinstance(value, FlightObservation) else value.get("diverted")
    return bool(raw) or "divert" in _status(value)


def _delay(value: FlightObservation | Mapping[str, Any]) -> int | None:
    raw = (
        value.delay_minutes if isinstance(value, FlightObservation) else value.get("delay_minutes")
    )
    try:
        return int(raw) if raw is not None else None
    except (TypeError, ValueError):
        return None


def _text(value: Any) -> str:
    return str(value).strip() if value is not None else ""


def _flight_number(value: str | None) -> str:
    return "".join((value or "").upper().split())


__all__ = ["FlightAlert", "FlightAlertNotifier", "flight_alert_for_change", "live_flight_states"]
