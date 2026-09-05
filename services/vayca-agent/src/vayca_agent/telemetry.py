"""Local operator report: python -m vayca_agent.telemetry --tenant-id UUID --user-id UUID."""

import argparse
import asyncio
import json
from uuid import UUID

from vayca_agent.config import Settings
from vayca_agent.db.session import create_engine, create_session_factory
from vayca_agent.services.coordinator import ApplicationCoordinator


async def read_events(settings, tenant_id, user_id):
    engine = create_engine(settings.database_url)
    try:
        coordinator = ApplicationCoordinator(create_session_factory(engine))
        return (await coordinator.get_telemetry(tenant_id, user_id, 100))["events"]
    finally:
        await engine.dispose()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tenant-id", type=UUID, required=True)
    parser.add_argument("--user-id", type=UUID, required=True)
    args = parser.parse_args()
    settings = Settings()
    events = asyncio.run(read_events(settings, args.tenant_id, args.user_id))
    print("# Vayca conversation telemetry\n")
    print("Latest 100 events for this user. Provider accepted does not mean delivered/read.\n")
    print("| Time | Event | Details | Message |\n|---|---|---|---|")
    for event in events:
        details = json.dumps(event["details"], ensure_ascii=True).replace("|", "\\|")
        print(f"| {event['at']} | {event['event']} | {details} | {event['message_id'][:8]} |")
    if not events:
        print("\nNo instrumented conversations yet. Send a WhatsApp message, then rerun.")


if __name__ == "__main__":
    main()
