"""Standalone async monitor worker for provider polling and change callbacks."""

from __future__ import annotations

import asyncio
import hashlib
import inspect
import json
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import or_, select

from vayca_agent.db.models import MonitoringObservation, MonitoringSubscription
from vayca_agent.db.repositories import Repository
from vayca_agent.db.session import UnitOfWork
from vayca_agent.domain.providers import FlightObservation
from vayca_agent.logging import get_logger, log_request
from vayca_agent.providers.registry import ProviderRegistry
from vayca_agent.services.readiness import record_poll

MonitorCallback = Callable[["MonitorChange", Repository], Awaitable[object] | None]

MATERIAL_FLIGHT_FIELDS = (
    "flight_number",
    "provider_flight_id",
    "status",
    "origin_airport",
    "destination_airport",
    "departure_at",
    "arrival_at",
    "scheduled_departure_at",
    "estimated_departure_at",
    "actual_departure_at",
    "scheduled_arrival_at",
    "estimated_arrival_at",
    "actual_arrival_at",
    "delay_minutes",
    "departure_terminal",
    "departure_gate",
    "arrival_terminal",
    "arrival_gate",
    "departure_check_in_desk",
    "arrival_baggage_belt",
    "cancelled",
    "diverted",
    "provider",
    "source",
)


@dataclass(frozen=True, slots=True)
class MonitorChange:
    """One persisted observation and whether it changed the prior state."""

    tenant_id: UUID
    subscription_id: UUID
    provider: str
    subject: str
    changed: bool
    fingerprint: str
    observation: FlightObservation | None
    status: str
    observed_at: datetime
    previous_payload: Mapping[str, Any] | None = None
    state_sequence: int | None = None

    @property
    def is_changed(self) -> bool:
        return self.changed


class MonitorLeaseLost(RuntimeError):
    """A stale monitor worker cannot commit a provider result."""


class MonitorWorker:
    """Poll due subscriptions in bounded intervals outside the API process."""

    def __init__(
        self,
        session_factory: Callable[[], Any],
        provider_registry: ProviderRegistry,
        *,
        on_change: MonitorCallback | None = None,
        min_interval_seconds: int = 1,
        max_interval_seconds: int = 86_400,
        poll_interval_seconds: int = 30,
        monitor_lease_seconds: int = 120,
    ) -> None:
        if min_interval_seconds <= 0:
            raise ValueError("min_interval_seconds must be positive")
        if max_interval_seconds < min_interval_seconds:
            raise ValueError("max_interval_seconds must be at least the minimum")
        if poll_interval_seconds <= 0:
            raise ValueError("poll_interval_seconds must be positive")
        if monitor_lease_seconds <= 0:
            raise ValueError("monitor_lease_seconds must be positive")
        self.session_factory = session_factory
        self.provider_registry = provider_registry
        self.on_change = on_change
        self.min_interval_seconds = min_interval_seconds
        self.max_interval_seconds = max_interval_seconds
        self.monitor_lease_seconds = monitor_lease_seconds
        self.poll_interval_seconds = min(
            max(poll_interval_seconds, min_interval_seconds), max_interval_seconds
        )

    async def poll_once(
        self,
        tenant_id: UUID,
        *,
        at: datetime | None = None,
        limit: int = 100,
    ) -> list[MonitorChange]:
        """Poll all due subscriptions for one tenant and invoke changes."""

        now = _aware(at) or datetime.now(UTC)
        if limit <= 0:
            return []
        subscriptions = await self._claim_due(tenant_id, now, limit)

        changes: list[MonitorChange] = []
        for subscription_id, provider, subject, interval, trip_id, claim_token in subscriptions:
            del trip_id
            try:
                change = await self.poll_subscription(
                    tenant_id,
                    subscription_id,
                    provider=provider,
                    subject=subject,
                    interval_seconds=interval,
                    claim_token=claim_token,
                    at=now,
                )
            except MonitorLeaseLost:
                continue
            changes.append(change)
        await record_poll(self.session_factory, tenant_id, "monitor")
        log_request(
            get_logger(),
            "worker_poll",
            tenant_id=tenant_id,
            role="monitor",
            count=len(changes),
            claimed=len(subscriptions),
            claim_lost=len(subscriptions) - len(changes),
        )
        return changes

    async def _claim_due(
        self, tenant_id: UUID, now: datetime, limit: int
    ) -> list[tuple[UUID, str, str, int, UUID | None, UUID]]:
        claims: list[tuple[UUID, str, str, int, UUID | None, UUID]] = []
        lease_now = datetime.now(UTC)
        async with UnitOfWork(self.session_factory) as uow:
            session = _session(uow)
            result = await session.execute(
                select(MonitoringSubscription)
                .where(
                    MonitoringSubscription.tenant_id == tenant_id,
                    MonitoringSubscription.status == "active",
                    or_(
                        MonitoringSubscription.next_check_at.is_(None),
                        MonitoringSubscription.next_check_at <= now,
                    ),
                    or_(
                        MonitoringSubscription.monitor_claim_token.is_(None),
                        MonitoringSubscription.monitor_lease_expires_at.is_(None),
                        MonitoringSubscription.monitor_lease_expires_at <= lease_now,
                    ),
                )
                .order_by(MonitoringSubscription.next_check_at, MonitoringSubscription.created_at)
                .limit(limit)
                .with_for_update(skip_locked=True)
            )
            for subscription in result.scalars():
                claim_token = uuid4()
                subscription.monitor_claim_token = claim_token
                subscription.monitor_lease_expires_at = lease_now + timedelta(
                    seconds=self.monitor_lease_seconds
                )
                claims.append(
                    (
                        subscription.id,
                        subscription.provider,
                        subscription.subject,
                        subscription.interval_seconds,
                        subscription.trip_id,
                        claim_token,
                    )
                )
        return claims

    async def poll_subscription(
        self,
        tenant_id: UUID,
        subscription_id: UUID,
        *,
        provider: str | None = None,
        subject: str | None = None,
        interval_seconds: int | None = None,
        claim_token: UUID | None = None,
        at: datetime | None = None,
    ) -> MonitorChange:
        """Poll one subscription through the configured flight provider."""

        now = _aware(at) or datetime.now(UTC)
        if provider is None or subject is None or interval_seconds is None:
            async with UnitOfWork(self.session_factory) as uow:
                session = _session(uow)
                result = await session.execute(
                    select(MonitoringSubscription).where(
                        MonitoringSubscription.tenant_id == tenant_id,
                        MonitoringSubscription.id == subscription_id,
                    )
                )
                subscription = result.scalar_one_or_none()
                if subscription is None:
                    raise ValueError(f"monitoring subscription {subscription_id} is not in scope")
                provider = subscription.provider
                subject = subscription.subject
                interval_seconds = subscription.interval_seconds
        assert provider is not None
        assert subject is not None
        assert interval_seconds is not None
        bounded_interval = min(
            max(int(interval_seconds), self.min_interval_seconds), self.max_interval_seconds
        )

        observation: FlightObservation | None = None
        status = "unavailable"
        payload: Mapping[str, Any] = {"subject": subject}
        fingerprint = fingerprint_for_observation(None, subject=subject)
        try:
            flight = self.provider_registry.get("flight", provider)
            if flight is None:
                status = "provider_unavailable"
            else:
                flight_number, separator, date_text = subject.partition("#")
                departure_date = date.fromisoformat(date_text) if separator else None
                raw = await flight.observe(
                    flight_number,
                    departure_date=departure_date,
                )
                observation = _observation(raw)
                if observation is not None:
                    status = observation.status
                    payload = observation.model_dump(mode="json")
                    fingerprint = fingerprint_for_observation(observation, subject=subject)
        except Exception as exc:
            status = "poll_failed"
            payload = {"subject": subject, "error": str(exc)[:1_000]}
            fingerprint = fingerprint_for_observation(
                {"status": status, "subject": subject, "error": str(exc)[:1_000]},
                subject=subject,
            )

        async with UnitOfWork(self.session_factory) as uow:
            repo = _repo(uow)
            session = _session(uow)
            query = select(MonitoringSubscription).where(
                MonitoringSubscription.tenant_id == tenant_id,
                MonitoringSubscription.id == subscription_id,
            )
            if claim_token is not None:
                lease_now = datetime.now(UTC)
                query = query.where(
                    MonitoringSubscription.status == "active",
                    MonitoringSubscription.monitor_claim_token == claim_token,
                    MonitoringSubscription.monitor_lease_expires_at > lease_now,
                )
            subscription = await session.scalar(query.with_for_update())
            if subscription is None:
                if claim_token is not None:
                    raise MonitorLeaseLost("monitor lease is no longer owned")
                raise ValueError(f"monitoring subscription {subscription_id} is not in scope")
            provider = subscription.provider
            subject = subscription.subject
            bounded_interval = min(
                max(subscription.interval_seconds, self.min_interval_seconds),
                self.max_interval_seconds,
            )
            previous_fingerprint, previous = await _current_state(session, tenant_id, subscription)
            if observation is not None:
                rejection = _freshness_rejection(observation, previous, now)
                if rejection is not None:
                    status = rejection
                    observation = None
            changed = (
                observation is not None
                and previous_fingerprint is not None
                and observation_changed(previous_fingerprint, observation, subject=subject)
            )
            state_sequence = subscription.last_state_sequence
            if observation is not None and (previous_fingerprint is None or changed):
                state_sequence += 1
            if observation is None:
                await repo.record_monitoring_observation(
                    tenant_id,
                    subscription_id=subscription_id,
                    status=status,
                    source=provider,
                    payload=payload,
                    observed_at=now,
                )
            elif previous_fingerprint is None or changed:
                await repo.record_monitoring_observation(
                    tenant_id,
                    subscription_id=subscription_id,
                    status=status,
                    source=provider,
                    payload=payload,
                    fingerprint=fingerprint,
                    observed_at=now,
                )
            if observation is not None:
                subscription.last_state_fingerprint = fingerprint
                subscription.last_state_payload = dict(payload)
                subscription.last_state_observed_at = now
                subscription.last_state_sequence = state_sequence
            subscription.last_checked_at = now
            subscription.next_check_at = now + timedelta(seconds=bounded_interval)
            change = MonitorChange(
                tenant_id=tenant_id,
                subscription_id=subscription_id,
                provider=provider,
                subject=subject,
                changed=changed,
                fingerprint=fingerprint,
                observation=observation,
                status=status,
                observed_at=now,
                previous_payload=previous,
                state_sequence=state_sequence if changed else None,
            )
            if changed and self.on_change is not None:
                callback_result = self.on_change(change, repo)
                if inspect.isawaitable(callback_result):
                    await callback_result
            if claim_token is not None:
                if subscription.monitor_lease_expires_at <= datetime.now(UTC):
                    raise MonitorLeaseLost("monitor lease expired during callback")
                subscription.monitor_claim_token = None
                subscription.monitor_lease_expires_at = None
        return change

    async def handle_provider_event(
        self,
        tenant_id: UUID,
        subscription_id: UUID,
        observation: FlightObservation | Mapping[str, Any],
        *,
        at: datetime | None = None,
    ) -> MonitorChange:
        """Persist a provider push using the same change callback boundary."""

        now = _aware(at) or datetime.now(UTC)
        value = _observation(observation)
        if value is None:
            raise ValueError("provider event must contain a flight observation")
        async with UnitOfWork(self.session_factory) as uow:
            session = _session(uow)
            subscription = await session.scalar(
                select(MonitoringSubscription)
                .where(
                    MonitoringSubscription.tenant_id == tenant_id,
                    MonitoringSubscription.id == subscription_id,
                )
                .with_for_update()
            )
            if subscription is None:
                raise ValueError(f"monitoring subscription {subscription_id} is not in scope")
            subject = subscription.subject
            provider = subscription.provider
            bounded_interval = min(
                max(subscription.interval_seconds, self.min_interval_seconds),
                self.max_interval_seconds,
            )
            fingerprint = fingerprint_for_observation(value, subject=subject)
            previous_fingerprint, previous = await _current_state(session, tenant_id, subscription)
            rejection = _freshness_rejection(value, previous, now)
            if rejection is not None:
                await _repo(uow).record_monitoring_observation(
                    tenant_id,
                    subscription_id=subscription_id,
                    status=rejection,
                    source=provider,
                    payload=value.model_dump(mode="json"),
                    observed_at=now,
                )
                return MonitorChange(
                    tenant_id=tenant_id,
                    subscription_id=subscription_id,
                    provider=provider,
                    subject=subject,
                    changed=False,
                    fingerprint=fingerprint,
                    observation=None,
                    status=rejection,
                    observed_at=now,
                    previous_payload=previous,
                )
            changed = previous_fingerprint is not None and observation_changed(
                previous_fingerprint, value, subject=subject
            )
            state_sequence = subscription.last_state_sequence
            if previous_fingerprint is None or changed:
                state_sequence += 1
            if previous_fingerprint is None or changed:
                await _repo(uow).record_monitoring_observation(
                    tenant_id,
                    subscription_id=subscription_id,
                    status=value.status,
                    source=provider,
                    payload=value.model_dump(mode="json"),
                    fingerprint=fingerprint,
                    observed_at=now,
                )
            subscription.last_state_fingerprint = fingerprint
            subscription.last_state_payload = value.model_dump(mode="json")
            subscription.last_state_observed_at = now
            subscription.last_state_sequence = state_sequence
            subscription.last_checked_at = now
            subscription.next_check_at = now + timedelta(seconds=bounded_interval)
            change = MonitorChange(
                tenant_id=tenant_id,
                subscription_id=subscription_id,
                provider=provider,
                subject=subject,
                changed=changed,
                fingerprint=fingerprint,
                observation=value,
                status=value.status,
                observed_at=now,
                previous_payload=previous,
                state_sequence=state_sequence if changed else None,
            )
            if changed and self.on_change is not None:
                callback_result = self.on_change(change, _repo(uow))
                if inspect.isawaitable(callback_result):
                    await callback_result
        return change

    async def run(
        self,
        tenant_id: UUID,
        *,
        stop_event: asyncio.Event | None = None,
    ) -> None:
        """Run the monitor loop; this entrypoint is intentionally not FastAPI."""

        event = stop_event or asyncio.Event()
        while not event.is_set():
            await self.poll_once(tenant_id)
            try:
                await asyncio.wait_for(event.wait(), timeout=self.poll_interval_seconds)
            except TimeoutError:
                continue


async def run_monitor_worker(
    worker: MonitorWorker,
    tenant_id: UUID,
    *,
    stop_event: asyncio.Event | None = None,
) -> None:
    """Explicit worker-process entrypoint used by deployment wrappers."""

    await worker.run(tenant_id, stop_event=stop_event)


def fingerprint_for_observation(
    observation: FlightObservation | Mapping[str, Any] | None,
    *,
    subject: str = "",
) -> str:
    """Hash material state while excluding poll time for stable retries."""

    if observation is None:
        value: Mapping[str, Any] = {"subject": subject, "status": "unavailable"}
    elif isinstance(observation, FlightObservation):
        value = observation.model_dump(mode="json")
    else:
        value = observation
    material = {"subject": subject, **{field: value.get(field) for field in MATERIAL_FLIGHT_FIELDS}}
    encoded = json.dumps(material, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(encoded.encode()).hexdigest()


def observation_changed(
    previous_fingerprint: str | None,
    observation: FlightObservation | Mapping[str, Any] | None,
    *,
    subject: str = "",
) -> bool:
    """Return whether an observation differs from the last material state."""

    return previous_fingerprint != fingerprint_for_observation(observation, subject=subject)


def _freshness_rejection(
    value: FlightObservation, previous: Mapping[str, Any] | None, now: datetime
) -> str | None:
    # Retrieval time cannot make old provider evidence fresh.
    evidence_at = value.last_updated or value.observed_at
    if evidence_at > now + timedelta(minutes=5):
        return "provider_future_timestamp"
    if evidence_at < now - timedelta(minutes=15):
        return "provider_stale"
    if previous:
        raw = previous.get("last_updated") or previous.get("observed_at")
        if raw:
            previous_at = datetime.fromisoformat(raw) if isinstance(raw, str) else raw
            if evidence_at < previous_at:
                return "provider_out_of_order"
    return None


def _observation(value: Any) -> FlightObservation | None:
    if value is None:
        return None
    if isinstance(value, FlightObservation):
        return value
    if isinstance(value, Mapping):
        return FlightObservation.model_validate(value)
    raise TypeError("flight provider returned an unsupported observation")


async def _current_state(
    session: Any, tenant_id: UUID, subscription: MonitoringSubscription
) -> tuple[str | None, Mapping[str, Any] | None]:
    if (
        subscription.last_state_fingerprint is not None
        and subscription.last_state_payload is not None
    ):
        return subscription.last_state_fingerprint, dict(subscription.last_state_payload)
    row = await session.scalar(
        select(MonitoringObservation)
        .where(
            MonitoringObservation.tenant_id == tenant_id,
            MonitoringObservation.subscription_id == subscription.id,
            MonitoringObservation.fingerprint.is_not(None),
        )
        .order_by(MonitoringObservation.observed_at.desc(), MonitoringObservation.created_at.desc())
        .limit(1)
    )
    if row is None:
        return None, None
    return row.fingerprint, dict(row.payload or {})


def _aware(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("monitor timestamps must include a timezone")
    return value.astimezone(UTC)


def _repo(uow: UnitOfWork) -> Repository:
    if uow.repository is None:
        raise RuntimeError("unit of work has not been entered")
    return uow.repository


def _session(uow: UnitOfWork) -> Any:
    if uow.session is None:
        raise RuntimeError("unit of work has not been entered")
    return uow.session


__all__ = [
    "MonitorChange",
    "MonitorLeaseLost",
    "MonitorWorker",
    "fingerprint_for_observation",
    "observation_changed",
    "run_monitor_worker",
]
