"""Minimal, identifier-only logging setup for the service."""

from __future__ import annotations

import logging
from typing import Any


def configure_logging(level: str = "INFO") -> None:
    """Configure process logging once without emitting request payloads."""

    numeric_level = getattr(logging, level.upper(), logging.INFO)
    logging.basicConfig(
        level=numeric_level,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )


def get_logger(name: str = "vayca-agent") -> logging.Logger:
    """Return a named logger for lifecycle/request identifiers."""

    return logging.getLogger(name)


def log_request(logger: logging.Logger, event: str, **identifiers: Any) -> None:
    """Log bounded identifiers only; callers must not pass message content."""

    logger.info(event, extra={key: str(value)[:300] for key, value in identifiers.items()})


__all__ = ["configure_logging", "get_logger", "log_request"]
