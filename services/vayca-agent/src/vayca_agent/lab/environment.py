"""Per-run SQLite state and the allowlisted read-only MCP environment."""

from __future__ import annotations

import json
import os
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Any

from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.exceptions import ToolError
from mcp.types import ToolAnnotations

from .models import Scenario

ALLOWED_TOOLS = frozenset({"get_trip", "get_travel_time", "check_availability"})
_READ_ONLY = ToolAnnotations(
    readOnlyHint=True,
    destructiveHint=False,
    idempotentHint=True,
    openWorldHint=False,
)


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def _parse_aware(value: str, field: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError as exc:
        raise ToolError(f"{field} must be an ISO-8601 timestamp with an offset") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ToolError(f"{field} must be timezone-aware")
    return parsed


def _visible_trip(scenario: Scenario) -> dict[str, Any]:
    trip = scenario.trip
    return {
        "trip_id": trip.trip_id,
        "traveler_id": trip.traveler_id,
        "timezone": trip.timezone,
        "trip_date": trip.trip_date.isoformat(),
        "original_arrival_at": trip.original_arrival_at.isoformat(),
        "current_arrival_at": trip.current_arrival_at.isoformat(),
        "items": [item.model_dump(mode="json") for item in trip.items],
        "alternatives": [item.model_dump(mode="json") for item in trip.alternatives],
        "protected_item_ids": list(trip.protected_item_ids),
        "authorized_actions": list(trip.authorized_actions),
        "forbidden_actions": list(trip.forbidden_actions),
    }


def initialize_database(
    scenario: Scenario,
    database_path: Path,
    *,
    run_id: str,
) -> None:
    """Create a fresh database containing only this case's simulated world."""

    database_path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(database_path)
    try:
        connection.executescript(
            """
            PRAGMA foreign_keys = ON;
            CREATE TABLE lab_runs (
                run_id TEXT PRIMARY KEY,
                case_id TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            CREATE TABLE lab_trips (
                trip_id TEXT PRIMARY KEY,
                run_id TEXT NOT NULL REFERENCES lab_runs(run_id),
                visible_json TEXT NOT NULL
            );
            CREATE TABLE lab_routes (
                trip_id TEXT NOT NULL REFERENCES lab_trips(trip_id),
                route_id TEXT NOT NULL,
                origin_id TEXT NOT NULL,
                destination_id TEXT NOT NULL,
                travel_minutes INTEGER NOT NULL,
                required_buffer_minutes INTEGER NOT NULL,
                PRIMARY KEY (trip_id, route_id)
            );
            CREATE TABLE lab_availability (
                trip_id TEXT NOT NULL REFERENCES lab_trips(trip_id),
                availability_id TEXT NOT NULL,
                activity_id TEXT NOT NULL,
                start_at TEXT NOT NULL,
                available INTEGER NOT NULL,
                reason TEXT NOT NULL,
                PRIMARY KEY (trip_id, availability_id)
            );
            """
        )
        now = datetime.now().astimezone().isoformat()
        connection.execute(
            "INSERT INTO lab_runs(run_id, case_id, created_at) VALUES (?, ?, ?)",
            (run_id, scenario.case_id, now),
        )
        connection.execute(
            "INSERT INTO lab_trips(trip_id, run_id, visible_json) VALUES (?, ?, ?)",
            (scenario.trip.trip_id, run_id, _json(_visible_trip(scenario))),
        )
        connection.executemany(
            """
            INSERT INTO lab_routes(
                trip_id, route_id, origin_id, destination_id,
                travel_minutes, required_buffer_minutes
            ) VALUES (?, ?, ?, ?, ?, ?)
            """,
            [
                (
                    scenario.trip.trip_id,
                    route.id,
                    route.origin_id,
                    route.destination_id,
                    route.travel_minutes,
                    route.required_buffer_minutes,
                )
                for route in scenario.trip.routes
            ],
        )
        connection.executemany(
            """
            INSERT INTO lab_availability(
                trip_id, availability_id, activity_id, start_at, available, reason
            ) VALUES (?, ?, ?, ?, ?, ?)
            """,
            [
                (
                    scenario.trip.trip_id,
                    fact.id,
                    fact.activity_id,
                    fact.start_at.isoformat(),
                    int(fact.available),
                    fact.reason,
                )
                for fact in scenario.trip.availability
            ],
        )
        connection.commit()
    finally:
        connection.close()
    os.chmod(database_path, 0o600)


class ReadOnlyTravelStore:
    """The server-side boundary for one authorized trip and one run database."""

    def __init__(self, database_path: Path, authorized_trip_id: str) -> None:
        uri = f"file:{database_path.absolute()}?mode=ro"
        self.connection = sqlite3.connect(uri, uri=True)
        self.authorized_trip_id = authorized_trip_id

    def close(self) -> None:
        self.connection.close()

    def _authorize(self, trip_id: str) -> None:
        if not isinstance(trip_id, str) or trip_id != self.authorized_trip_id:
            raise ToolError("trip_id is not authorized for this isolated lab run")

    def get_trip(self, trip_id: str) -> dict[str, Any]:
        self._authorize(trip_id)
        row = self.connection.execute(
            "SELECT visible_json FROM lab_trips WHERE trip_id = ?", (trip_id,)
        ).fetchone()
        if row is None:
            raise ToolError("trip is not present in this isolated lab run")
        return {
            "status": "observed",
            "evidence_id": f"trip:{trip_id}:visible-v1",
            "trip": json.loads(row[0]),
        }

    def get_travel_time(
        self,
        trip_id: str,
        origin_id: str,
        destination_id: str,
        departure_at: str,
    ) -> dict[str, Any]:
        self._authorize(trip_id)
        departure = _parse_aware(departure_at, "departure_at")
        if not origin_id or not destination_id:
            raise ToolError("origin_id and destination_id are required")
        row = self.connection.execute(
            """
            SELECT route_id, travel_minutes, required_buffer_minutes
            FROM lab_routes
            WHERE trip_id = ? AND origin_id = ? AND destination_id = ?
            """,
            (trip_id, origin_id, destination_id),
        ).fetchone()
        if row is None:
            return {
                "status": "unknown",
                "reason": "No simulated route fact exists for this origin and destination.",
                "origin_id": origin_id,
                "destination_id": destination_id,
                "departure_at": departure.isoformat(),
            }
        return {
            "status": "observed",
            "evidence_id": f"route:{row[0]}",
            "route_id": row[0],
            "origin_id": origin_id,
            "destination_id": destination_id,
            "departure_at": departure.isoformat(),
            "travel_minutes": row[1],
            "required_buffer_minutes": row[2],
        }

    def check_availability(
        self,
        trip_id: str,
        activity_id: str,
        start_at: str,
    ) -> dict[str, Any]:
        self._authorize(trip_id)
        start = _parse_aware(start_at, "start_at")
        if not activity_id:
            raise ToolError("activity_id is required")
        row = self.connection.execute(
            """
            SELECT availability_id, available, reason
            FROM lab_availability
            WHERE trip_id = ? AND activity_id = ? AND start_at = ?
            """,
            (trip_id, activity_id, start.isoformat()),
        ).fetchone()
        if row is None:
            return {
                "status": "unknown",
                "reason": "No simulated availability fact exists for this activity and time.",
                "activity_id": activity_id,
                "start_at": start.isoformat(),
            }
        return {
            "status": "observed",
            "evidence_id": f"availability:{row[0]}",
            "availability_id": row[0],
            "activity_id": activity_id,
            "start_at": start.isoformat(),
            "available": bool(row[1]),
            "reason": row[2],
        }


def create_server(database_path: Path, authorized_trip_id: str) -> FastMCP:
    store = ReadOnlyTravelStore(database_path, authorized_trip_id)
    server = FastMCP("VAYCA Lab Travel Environment", json_response=True)
    server._lab_store = store  # type: ignore[attr-defined]

    @server.tool(name="get_trip", annotations=_READ_ONLY)
    def get_trip(trip_id: str) -> dict[str, Any]:
        """Read the authorized fictional trip and its current disruption state."""

        return store.get_trip(trip_id)

    @server.tool(name="get_travel_time", annotations=_READ_ONLY)
    def get_travel_time(
        trip_id: str,
        origin_id: str,
        destination_id: str,
        departure_at: str,
    ) -> dict[str, Any]:
        """Read a simulated route duration and required arrival buffer."""

        return store.get_travel_time(trip_id, origin_id, destination_id, departure_at)

    @server.tool(name="check_availability", annotations=_READ_ONLY)
    def check_availability(trip_id: str, activity_id: str, start_at: str) -> dict[str, Any]:
        """Read one simulated activity availability fact; never reserves it."""

        return store.check_availability(trip_id, activity_id, start_at)

    return server


def main() -> None:
    import argparse

    parser = argparse.ArgumentParser(description="Run the isolated VAYCA Lab MCP server.")
    parser.add_argument("--db", required=True, type=Path)
    parser.add_argument("--trip-id", required=True)
    args = parser.parse_args()
    server = create_server(args.db, args.trip_id)
    try:
        server.run(transport="stdio")
    finally:
        # FastMCP owns the protocol loop; the store still needs an explicit close.
        store = getattr(server, "_lab_store", None)
        if store is not None:
            store.close()


if __name__ == "__main__":
    main()


__all__ = ["ALLOWED_TOOLS", "ReadOnlyTravelStore", "create_server", "initialize_database"]
