"""Run the provider monitor as a separate process or one-shot job."""

from __future__ import annotations

import argparse
import asyncio
import os
from uuid import UUID

from vayca_agent.config import get_settings, validate_runtime_settings
from vayca_agent.db.session import create_engine, create_session_factory
from vayca_agent.providers.registry import build_provider_registry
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
    validate_runtime_settings(settings, providers=True)
    engine = create_engine(settings.database_url)
    try:
        worker = MonitorWorker(
            create_session_factory(engine),
            build_provider_registry(settings),
            poll_interval_seconds=int(os.environ.get("MONITOR_POLL_INTERVAL_SECONDS", "30")),
        )
        tenant_id = _tenant_id()
        print(
            "monitor_worker_started "
            f"tenant_id={tenant_id} interval_seconds={worker.poll_interval_seconds}",
            flush=True,
        )
        if once:
            changes = await worker.poll_once(tenant_id)
            print(f"monitor_poll_complete changes={len(changes)}", flush=True)
        else:
            await run_monitor_worker(worker, tenant_id)
    finally:
        await engine.dispose()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--once", action="store_true", help="poll due subscriptions once")
    args = parser.parse_args()
    asyncio.run(_run(args.once))


if __name__ == "__main__":
    main()
