"""Observable trace records; this deliberately does not capture hidden reasoning."""

from __future__ import annotations

from datetime import UTC, datetime
from time import monotonic
from typing import Any


def json_safe(value: Any) -> Any:
    if hasattr(value, "model_dump"):
        return json_safe(value.model_dump(mode="json", by_alias=True))
    if isinstance(value, dict):
        return {str(key): json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [json_safe(item) for item in value]
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return str(value)


class TraceRecorder:
    def __init__(self) -> None:
        self.started = monotonic()
        self.events: list[dict[str, Any]] = []

    def record(self, kind: str, **payload: Any) -> str:
        event_id = f"event-{len(self.events) + 1:04d}"
        self.events.append(
            {
                "event_id": event_id,
                "timestamp": datetime.now(UTC).isoformat(),
                "elapsed_ms": round((monotonic() - self.started) * 1000),
                "kind": kind,
                **json_safe(payload),
            }
        )
        return event_id


__all__ = ["TraceRecorder", "json_safe"]
