"""Safe, provider-neutral errors for live integration boundaries."""

from __future__ import annotations

from collections.abc import Mapping


class ProviderError(RuntimeError):
    """An error the service or agent can safely reason about."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        retryable: bool = False,
        status_code: int | None = None,
        details: Mapping[str, object] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.retryable = retryable
        self.status_code = status_code
        self.details = dict(details or {})

    def as_dict(self) -> dict[str, object]:
        """Return a sanitized structured error for API/tool boundaries."""

        return {
            "code": self.code,
            "message": self.message,
            "retryable": self.retryable,
            **({"details": self.details} if self.details else {}),
        }


__all__ = ["ProviderError"]
