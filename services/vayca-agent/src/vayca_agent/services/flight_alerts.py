"""Transition-based flight alerts queued through the durable outbox."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import select

from vayca_agent.db.models import Conversation, MonitoringSubscription, Trip, TripItem
from vayca_agent.db.repositories import Repository
from vayca_agent.db.session import UnitOfWork
from vayca_agent.domain.enums import Channel, TripItemKind
from vayca_agent.domain.messages import OutboundMessage
from vayca_agent.domain.providers import FlightObservation
from vayca_agent.services.alert_timing import schedule_alert_available_at
from vayca_agent.services.outbox import enqueue
from vayca_agent.workers.monitor import MonitorChange


@dataclass(frozen=True, slots=True)
class FlightAlert:
    """A safe, user-facing change that is worth delivering."""

    event_type: str
    text: str
    details: Mapping[str, Any]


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
        if subscription.trip_id is not None:
            trip = await session.scalar(
                select(Trip)
                .where(
                    Trip.tenant_id == change.tenant_id,
                    Trip.id == subscription.trip_id,
                    Trip.owner_user_id == subscription.user_id,
                )
                .with_for_update()
            )
            if trip is None:
                return False
            try:
                item_id = UUID(str(subscription.metadata_json.get("trip_item_id", "")))
            except ValueError:
                return False
            item = await session.scalar(
                select(TripItem)
                .where(
                    TripItem.tenant_id == change.tenant_id,
                    TripItem.trip_id == trip.id,
                    TripItem.id == item_id,
                    TripItem.kind == TripItemKind.FLIGHT,
                )
                .with_for_update()
            )
            flight_number = subscription.subject.partition("#")[0]
            if item is None or _flight_number(item.external_id) != _flight_number(flight_number):
                return False
        conversation = await session.scalar(
            select(Conversation)
            .where(
                Conversation.tenant_id == change.tenant_id,
                Conversation.owner_user_id == subscription.user_id,
                Conversation.provider == "whatsapp",
                Conversation.channel == Channel.WHATSAPP,
            )
            .order_by(Conversation.updated_at.desc())
            .limit(1)
        )
        if (
            conversation is None
            or conversation.metadata_json.get("reminder_delivery_enabled") is not True
        ):
            return False
        identity = await repo.find_channel_identity_for_user(
            change.tenant_id,
            provider="whatsapp",
            channel=Channel.WHATSAPP,
            user_id=subscription.user_id,
        )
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


__all__ = ["FlightAlert", "FlightAlertNotifier", "flight_alert_for_change"]
