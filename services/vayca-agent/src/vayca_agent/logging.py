"""Minimal, identifier-only logging setup for the service."""

from __future__ import annotations

import asyncio
import json
import logging
import re
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

_EVENTS = {
    "agent_runtime_started",
    "agent_runtime_stopped",
    "provider_cache",
    "provider_request",
    "http_request",
    "worker_started",
    "worker_poll",
    "process_failed",
    "telemetry_write_failed",
    "migration_started",
    "migration_completed",
}
_ENUMS = {
    "environment": {"development", "test", "staging", "production"},
    "provider": {
        "fake",
        "unknown",
        "weatherapi",
        "aerodatabox",
        "open-meteo",
        "flightaware",
        "airlabs",
    },
    "operation": {"get_weather", "get_flight_status"},
    "role": {"inbox", "delivery", "monitor"},
}
_OUTCOMES = {
    "completed",
    "review",
    "failed",
    "pending",
    "busy",
    "missing",
    "retry",
    "accepted",
    "delivered",
    "read",
    "unknown",
    "expired",
    "ignored",
}


def _fields(values):
    result = {}
    for key, value in values.items():
        if key in {"tenant_id", "user_id", "request_id", "work_id", "trip_id"}:
            try:
                result[key] = str(UUID(str(value)))
            except (ValueError, TypeError, AttributeError):
                continue
        elif key in _ENUMS and isinstance(value, str) and value in _ENUMS[key]:
            result[key] = value
        elif key in {"success", "hit"} and isinstance(value, bool):
            result[key] = value
        elif (
            key in {"latency_ms", "interval_seconds", "count"}
            and type(value) is int
            and 0 <= value <= 10**9
        ):
            result[key] = value
        elif key == "status_code" and (
            value == "network" or type(value) is int and 100 <= value <= 599
        ):
            result[key] = value
        elif key == "route" and isinstance(value, str) and re.fullmatch(r"[a-z_]{1,80}", value):
            result[key] = value  # Declared endpoint name only, never request.url/path.
        elif key == "outcomes" and isinstance(value, dict):
            result[key] = {
                k: v
                for k, v in value.items()
                if k in _OUTCOMES and type(v) is int and 0 <= v <= 10**9
            }
    return result


class IdentifierFormatter(logging.Formatter):
    """Unknown library messages and exception text are not safe operational fields."""

    def format(self, record):
        data = {
            "at": datetime.fromtimestamp(record.created, UTC).isoformat(),
            "level": record.levelname,
            "event": "runtime_log",
        }
        component = record.name.split(".")[0]
        data["component"] = (
            component
            if component
            in {
                "vayca",
                "vayca_agent",
                "vayca-agent",
                "uvicorn",
                "httpx",
                "httpcore",
                "sqlalchemy",
                "asyncio",
                "openai",
                "alembic",
            }
            else "runtime"
        )
        event = getattr(record, "vayca_event", None)
        if event in _EVENTS:
            data.update(event=event, **_fields(getattr(record, "vayca_fields", {})))
        execution = getattr(record, "vayca_execution", None)
        if isinstance(execution, dict):
            from vayca_agent.services.execution_trace import execution_log_payload

            data.update(event="agent_execution", execution=execution_log_payload(execution))
        if record.exc_info and record.exc_info[0]:
            data["error_type"] = record.exc_info[0].__name__
        return json.dumps(data, separators=(",", ":"))


def configure_logging(level: str = "INFO") -> None:
    """Configure process logging once without emitting request payloads."""

    numeric_level = getattr(logging, level.upper(), logging.INFO)
    root = logging.getLogger()
    root.setLevel(numeric_level)
    if not root.handlers:
        root.addHandler(logging.StreamHandler())
    # Uvicorn owns non-propagating handlers; root configuration alone misses them.
    for logger in (
        root,
        logging.getLogger("uvicorn"),
        logging.getLogger("uvicorn.error"),
        logging.getLogger("uvicorn.access"),
    ):
        for handler in logger.handlers:
            handler.setFormatter(IdentifierFormatter())
    # Our endpoint-name event replaces access lines containing raw paths and tokens.
    logging.getLogger("uvicorn.access").disabled = True


def get_logger(name: str = "vayca-agent") -> logging.Logger:
    """Return a named logger for lifecycle/request identifiers."""

    return logging.getLogger(name)


def log_request(logger: logging.Logger, event: str, **identifiers: Any) -> None:
    """Allowlist operational fields; unknown keys/values never reach a handler."""

    logger.info(
        "",
        extra={
            "vayca_event": event if event in _EVENTS else "runtime_log",
            "vayca_fields": _fields(identifiers),
        },
    )


def run_process(coroutine):
    """Configure before startup and report crashes without credential-bearing tracebacks."""
    configure_logging()
    try:
        asyncio.run(coroutine)
    except Exception:
        get_logger().error("", extra={"vayca_event": "process_failed"}, exc_info=True)
        raise SystemExit(1) from None


__all__ = ["configure_logging", "get_logger", "log_request", "run_process"]
