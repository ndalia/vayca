"""Run the provider monitor as a separate process or one-shot job."""

from __future__ import annotations

import argparse
import os
from uuid import UUID

from vayca_agent.config import get_settings, validate_runtime_settings
from vayca_agent.db.session import create_engine, create_session_factory
from vayca_agent.logging import get_logger, log_request, run_process
from vayca_agent.providers.registry import build_flight_registry
from vayca_agent.services.flight_alerts import FlightAlertNotifier
from vayca_agent.workers.monitor import MonitorWorker, run_monitor_worker


def _tenant_id() -> UUID:
    value = os.environ.get("MONITOR_TENANT_ID", "").strip()
    if not value:
        raise SystemExit("MONITOR_TENANT_ID is required")
    try:
        return UUID(value)
    except ValueError as exc:
        raise SystemExit("MONITOR_TENANT_ID must be a UUID") from exc


async def _run(once: bool) -> None:
    settings = get_settings()
    validate_runtime_settings(settings)
    tenant_id = _tenant_id()
    interval = int(os.environ.get("MONITOR_POLL_INTERVAL_SECONDS", "30"))
    registry = build_flight_registry(settings)
    engine = None
    try:
        engine = create_engine(settings.database_url)
        session_factory = create_session_factory(engine)
        notifier = FlightAlertNotifier(session_factory)
        worker = MonitorWorker(
            session_factory,
            registry,
            poll_interval_seconds=interval,
            on_change=notifier.notify,
        )
        log_request(
            get_logger(),
            "worker_started",
            tenant_id=tenant_id,
            role="monitor",
            interval_seconds=worker.poll_interval_seconds,
        )
        if once:
            await worker.poll_once(tenant_id)
        else:
            await run_monitor_worker(worker, tenant_id)
    finally:
        try:
            if engine is not None:
                await engine.dispose()
        finally:
            close = getattr(registry.flight, "aclose", None)
            if close is not None:
                await close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--once", action="store_true", help="poll due subscriptions once")
    args = parser.parse_args()
    run_process(_run(args.once))


if __name__ == "__main__":
    main()
