"""Drain redacted agent-failure events into GitHub Issues."""

from __future__ import annotations

import argparse
import asyncio

from vayca_agent.config import get_settings
from vayca_agent.db.session import create_engine, create_session_factory
from vayca_agent.logging import get_logger, log_request, run_process
from vayca_agent.services.failure_issues import sync_failure_events


async def run(*, once: bool, limit: int | None) -> None:
    settings = get_settings()
    engine = create_engine(settings.database_url)
    session_factory = create_session_factory(engine)
    try:
        while True:
            summary = await sync_failure_events(session_factory, settings, limit=limit)
            log_request(
                get_logger(),
                "failure_issue_worker_poll",
                role="failure_issue_sync",
                claimed=summary.claimed,
                processed=summary.processed,
                failed=summary.failed,
                dry_run=summary.dry_run,
                disabled=summary.disabled,
            )
            if once:
                return
            await asyncio.sleep(30)
    finally:
        await engine.dispose()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--once", action="store_true", help="drain one bounded batch")
    parser.add_argument("--limit", type=int, default=None)
    args = parser.parse_args()
    run_process(run(once=args.once, limit=args.limit))


if __name__ == "__main__":
    main()
