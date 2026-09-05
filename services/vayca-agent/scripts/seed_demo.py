"""Seed the stable Chicago fixture used by the VAYCA agent demo."""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
from pathlib import Path

SERVICE_ROOT = Path(__file__).resolve().parents[1]
if str(SERVICE_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(SERVICE_ROOT / "src"))

from demo_disruption import (  # noqa: E402
    DEFAULT_DATABASE_URL,
    DEMO_DATE,
    DEMO_DINNER_ID,
    DEMO_FLIGHT_ID,
    DEMO_HOTEL_ID,
    DEMO_RENTAL_ID,
    DemoRuntime,
    build_fixture,
)


async def seed(*, database_url: str | None, memory: bool) -> None:
    fixture = build_fixture()
    runtime = DemoRuntime(fixture, database_url=database_url, memory=memory)
    await runtime.open()
    try:
        await runtime.seed()
        operation = "prepared" if memory else "seeded"
        print(f"{operation} mode={'memory' if memory else 'postgres'}")
        print(f"tenant_id={fixture.tenant_id}")
        print(f"user_id={fixture.user.id} display_name={fixture.user.display_name}")
        print(f"trip_id={fixture.trip.id} name={fixture.trip.name} date={DEMO_DATE}")
        print(
            "item_ids="
            f"flight:{DEMO_FLIGHT_ID},"
            f"dinner:{DEMO_DINNER_ID},"
            f"rental:{DEMO_RENTAL_ID},"
            f"hotel:{DEMO_HOTEL_ID}"
        )
    finally:
        await runtime.close()


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--database-url",
        default=os.environ.get("DATABASE_URL") or DEFAULT_DATABASE_URL,
        help="PostgreSQL URL; defaults to DATABASE_URL or the Docker Compose URL",
    )
    parser.add_argument(
        "--memory",
        action="store_true",
        help="Preview the stable fixture without writing PostgreSQL",
    )
    return parser


if __name__ == "__main__":
    try:
        args = _parser().parse_args()
        asyncio.run(
            seed(database_url=None if args.memory else args.database_url, memory=args.memory)
        )
    except (OSError, RuntimeError, ValueError) as exc:
        raise SystemExit(f"seed failed: {exc}") from exc
