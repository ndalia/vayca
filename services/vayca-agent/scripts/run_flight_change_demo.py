"""Run the credential-free flight-change loop against a dedicated test database."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
from datetime import UTC, datetime, timedelta
from urllib.parse import urlsplit
from uuid import uuid4

from sqlalchemy import select

from vayca_agent.channels.console import ConsoleChannelAdapter
from vayca_agent.channels.registry import ChannelRegistry
from vayca_agent.db.models import MonitoringObservation, MonitoringSubscription, OutboundDelivery
from vayca_agent.db.repositories import Repository
from vayca_agent.db.session import create_engine, create_session_factory
from vayca_agent.domain.enums import Channel
from vayca_agent.domain.providers import FlightObservation
from vayca_agent.providers.fake import FakeFlightProvider
from vayca_agent.providers.registry import ProviderRegistry
from vayca_agent.services.flight_alerts import FlightAlertNotifier
from vayca_agent.services.outbox import drain_once
from vayca_agent.workers.monitor import MonitorWorker

DEMO_SUBJECT = "UA218#2026-09-02"
DEMO_NOW = datetime(2026, 9, 2, 12, 0, tzinfo=UTC)


def _database_url(value: str | None) -> str:
    url = value or os.environ.get("DATABASE_URL", "")
    parsed = urlsplit(url)
    if (
        parsed.scheme not in {"postgresql", "postgresql+psycopg"}
        or parsed.hostname not in {"postgres", "localhost", "127.0.0.1", "::1"}
        or parsed.path != "/vayca_test"
        or parsed.query
        or parsed.fragment
    ):
        raise SystemExit(
            "The synthetic flight demo only accepts a local PostgreSQL database named vayca_test"
        )
    return url


def _flight(gate: str, observed_at: datetime) -> FlightObservation:
    return FlightObservation(
        flight_number="UA218",
        observed_at=observed_at,
        status="scheduled",
        departure_at=datetime(2026, 9, 2, 18, 0, tzinfo=UTC),
        departure_gate=gate,
        source="synthetic-flight",
    )


async def run(database_url: str) -> dict[str, object]:
    engine = create_engine(database_url)
    factory = create_session_factory(engine)
    try:
        async with factory() as session:
            repo = Repository(session)
            tenant = await repo.create_tenant(
                f"synthetic-flight-{os.urandom(4).hex()}", "Synthetic flight monitor"
            )
            user = await repo.create_user(tenant.id, display_name="Synthetic traveler")
            identity = await repo.create_channel_identity(
                tenant.id,
                provider="whatsapp",
                channel=Channel.WHATSAPP,
                external_identity="+15555550125",
                user_id=user.id,
            )
            await repo.create_conversation(
                tenant.id,
                owner_user_id=user.id,
                channel_identity_id=identity.id,
                provider="whatsapp",
                channel=Channel.WHATSAPP,
                external_thread_id=f"synthetic-flight-{tenant.id}",
                metadata={"reminder_delivery_enabled": True},
            )
            subscription = await repo.create_monitoring_subscription(
                tenant.id,
                provider="fake",
                subject=DEMO_SUBJECT,
                user_id=user.id,
                interval_seconds=1,
                next_check_at=DEMO_NOW,
            )
            await session.commit()

        provider = FakeFlightProvider({"UA218": _flight("A4", DEMO_NOW)})
        providers = ProviderRegistry()
        providers.register("flight", "fake", provider)
        notifier = FlightAlertNotifier(factory)
        worker = MonitorWorker(factory, providers, on_change=notifier.notify)

        baseline = (await worker.poll_once(tenant.id, at=DEMO_NOW))[0]
        provider.observations["UA218"] = _flight("A4", DEMO_NOW + timedelta(minutes=1))
        same = (await worker.poll_once(tenant.id, at=DEMO_NOW + timedelta(seconds=1)))[0]
        provider.observations["UA218"] = _flight("B12", DEMO_NOW + timedelta(minutes=2))
        changed = (await worker.poll_once(tenant.id, at=DEMO_NOW + timedelta(seconds=2)))[0]
        provider.observations["UA218"] = _flight("B12", DEMO_NOW + timedelta(minutes=3))
        repeated = (await worker.poll_once(tenant.id, at=DEMO_NOW + timedelta(seconds=3)))[0]
        provider.observations["UA218"] = _flight("A4", DEMO_NOW + timedelta(minutes=4))
        returned = (await worker.poll_once(tenant.id, at=DEMO_NOW + timedelta(seconds=4)))[0]
        provider.observations.pop("UA218")
        unavailable = (await worker.poll_once(tenant.id, at=DEMO_NOW + timedelta(seconds=5)))[0]

        async with factory() as session, session.begin():
            current = await session.scalar(
                select(MonitoringSubscription).where(
                    MonitoringSubscription.tenant_id == tenant.id,
                    MonitoringSubscription.id == subscription.id,
                )
            )
            current.monitor_claim_token = uuid4()
            current.monitor_lease_expires_at = datetime.now(UTC) - timedelta(seconds=1)
        provider.observations["UA218"] = _flight("B12", DEMO_NOW + timedelta(seconds=299))
        concurrent = await asyncio.gather(
            MonitorWorker(factory, providers, on_change=notifier.notify).poll_once(
                tenant.id, at=DEMO_NOW + timedelta(seconds=6)
            ),
            MonitorWorker(factory, providers, on_change=notifier.notify).poll_once(
                tenant.id, at=DEMO_NOW + timedelta(seconds=6)
            ),
        )

        console = ConsoleChannelAdapter()
        delivery_counts = await drain_once(
            factory, ChannelRegistry({"whatsapp": console}), tenant.id
        )
        async with factory() as session:
            observations = list(
                await session.scalars(
                    select(MonitoringObservation)
                    .where(MonitoringObservation.tenant_id == tenant.id)
                    .order_by(MonitoringObservation.observed_at)
                )
            )
            deliveries = list(
                await session.scalars(
                    select(OutboundDelivery).where(OutboundDelivery.tenant_id == tenant.id)
                )
            )
            current = await session.scalar(
                select(MonitoringSubscription).where(
                    MonitoringSubscription.tenant_id == tenant.id,
                    MonitoringSubscription.id == subscription.id,
                )
            )

        if [
            baseline.changed,
            same.changed,
            changed.changed,
            repeated.changed,
            returned.changed,
        ] != [False, False, True, False, True]:
            raise AssertionError("unexpected synthetic change sequence")
        if unavailable.changed or unavailable.observation is not None:
            raise AssertionError("provider unavailability was treated as a flight change")
        changes = [change for batch in concurrent for change in batch]
        if len(changes) != 1 or changes[0].changed is not True:
            raise AssertionError("concurrent polling did not recover one claimed transition")
        if len(observations) != 5 or len(deliveries) != 3 or len(console.messages) != 3:
            raise AssertionError("synthetic observation or delivery counts are incorrect")
        if current is None or current.last_state_payload.get("departure_gate") != "B12":
            raise AssertionError("current successful flight state was not persisted")
        if current.monitor_claim_token is not None or current.monitor_lease_expires_at is not None:
            raise AssertionError("monitor claim was not released after commit")
        if delivery_counts != {"accepted": 3}:
            raise AssertionError(f"unexpected delivery outcomes: {delivery_counts}")

        return {
            "status": "passed",
            "synthetic": True,
            "tenant_id": str(tenant.id),
            "observations": {
                "total": len(observations),
                "successful_states": sum(row.fingerprint is not None for row in observations),
                "unavailable": sum(row.fingerprint is None for row in observations),
            },
            "alerts_queued": len(deliveries),
            "delivery_counts": delivery_counts,
            "claim_recovery": True,
            "console_messages": [message.text for message in console.messages],
        }
    finally:
        await engine.dispose()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database-url", help="dedicated local vayca_test PostgreSQL URL")
    args = parser.parse_args()
    result = asyncio.run(run(_database_url(args.database_url)))
    print(json.dumps(result, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
