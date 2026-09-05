"""Small process-local TTL cache used to protect provider quotas."""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import TypeVar

T = TypeVar("T")


@dataclass(slots=True)
class _Entry[T]:
    expires_at: float
    value: T


class TTLCache[T]:
    """A bounded-by-use cache; Redis can replace this seam for multi-worker use."""

    # ponytail: process-local cache is enough for one API worker; use Redis for shared quotas.
    def __init__(self, *, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._entries: dict[str, _Entry[T]] = {}

    def get(self, key: str) -> tuple[bool, T | None]:
        entry = self._entries.get(key)
        if entry is None:
            return False, None
        if entry.expires_at <= self._clock():
            self._entries.pop(key, None)
            return False, None
        return True, entry.value

    def put(self, key: str, value: T, ttl_seconds: float) -> None:
        self._entries[key] = _Entry(self._clock() + max(0, ttl_seconds), value)


__all__ = ["TTLCache"]
