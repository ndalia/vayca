"""Provider-neutral failure attribution with a deliberately small safe packet."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from enum import StrEnum
from hashlib import sha256
from typing import Any
from uuid import UUID

import httpx
from pydantic import Field, field_validator

from vayca_agent.domain.base import DomainModel


class FailureCategory(StrEnum):
    INVALID_INPUT = "invalid_input"
    DESTINATION_UNVERIFIED = "destination_unverified"
    CONFIGURATION = "configuration"
    AUTHENTICATION = "authentication"
    AUTHORIZATION = "authorization"
    RATE_LIMITED = "rate_limited"
    TIMEOUT = "timeout"
    NETWORK = "network"
    PROVIDER_UNAVAILABLE = "provider_unavailable"
    PROVIDER_CONTRACT = "provider_contract"
    ROUTING = "routing"
    PERSISTENCE = "persistence"
    INTERNAL = "internal"


_SAFE_CONTEXT_KEYS = frozenset(
    {
        "boundary",
        "input_shape",
        "response_shape",
        "route_kind",
        "phase",
        "provider_call_index",
        "attempt",
        "http_status",
        "fixture_id",
    }
)
_SAFE_TOKEN = re.compile(r"^[A-Za-z0-9._:-]{1,200}$")
_SAFE_CODE = re.compile(r"^[a-z][a-z0-9_]{1,100}$")


def _safe_context(value: Any) -> dict[str, str | int | bool]:
    if not isinstance(value, Mapping):
        return {}
    result: dict[str, str | int | bool] = {}
    for key, item in value.items():
        key_text = str(key)
        if key_text not in _SAFE_CONTEXT_KEYS:
            continue
        if isinstance(item, bool):
            result[key_text] = item
        elif isinstance(item, int) and not isinstance(item, bool):
            result[key_text] = max(-1_000_000, min(item, 1_000_000))
        elif isinstance(item, str):
            value_text = " ".join(item.split())[:120]
            if value_text and _SAFE_TOKEN.fullmatch(value_text):
                result[key_text] = value_text
    return result


class FailureObservation(DomainModel):
    """A bounded failure fact safe to persist, export, or send to GitHub."""

    category: FailureCategory
    code: str = Field(min_length=2, max_length=100, pattern=r"^[a-z][a-z0-9_]{1,100}$")
    stage: str = Field(min_length=1, max_length=80, pattern=r"^[a-z][a-z0-9_]{0,79}$")
    operation: str = Field(min_length=1, max_length=120, pattern=r"^[a-z][a-z0-9_]{0,119}$")
    provider: str = Field(
        default="unknown",
        min_length=1,
        max_length=100,
        pattern=r"^[a-z][a-z0-9_.:-]{0,99}$",
    )
    retryable: bool = False
    status_code: int | None = Field(default=None, ge=100, le=599)
    safe_context: dict[str, str | int | bool] = Field(default_factory=dict)
    provider_request_id: str | None = Field(default=None, max_length=200)
    cause_id: UUID | None = None

    @field_validator("safe_context", mode="before")
    @classmethod
    def redact_context(cls, value: Any) -> dict[str, str | int | bool]:
        return _safe_context(value)

    @field_validator("provider_request_id", mode="before")
    @classmethod
    def redact_request_id(cls, value: Any) -> str | None:
        text = str(value).strip() if value is not None else ""
        return text if _SAFE_TOKEN.fullmatch(text) else None

    @property
    def fingerprint(self) -> str:
        payload = {
            "category": self.category.value,
            "code": self.code,
            "stage": self.stage,
            "operation": self.operation,
            "provider": self.provider,
            "status_code": self.status_code,
            "safe_context": {
                key: value for key, value in self.safe_context.items() if key != "attempt"
            },
        }
        return sha256(
            json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()

    def packet(self) -> dict[str, Any]:
        """Return the only representation allowed across the failure boundary."""

        return {
            "category": self.category.value,
            "code": self.code,
            "stage": self.stage,
            "operation": self.operation,
            "provider": self.provider,
            "retryable": self.retryable,
            "status_code": self.status_code,
            "safe_context": dict(self.safe_context),
            "provider_request_id": self.provider_request_id,
            "fingerprint": self.fingerprint,
        }


class FailureAttributionError(ValueError):
    """An expected boundary exception carrying a typed safe observation."""

    def __init__(self, message: str, observation: FailureObservation) -> None:
        super().__init__(message)
        self.observation = observation


def _provider_request_id(exc: BaseException) -> str | None:
    response = getattr(exc, "response", None)
    headers = getattr(response, "headers", None)
    if headers is None:
        return None
    return headers.get("x-request-id") or headers.get("x-goog-request-id")


def observation_from_exception(
    exc: BaseException,
    *,
    provider: str = "unknown",
    operation: str = "unknown",
    stage: str = "agent",
    safe_context: Mapping[str, Any] | None = None,
    code_override: str | None = None,
) -> FailureObservation:
    """Classify without reading an exception message or provider payload."""

    if isinstance(exc, FailureAttributionError):
        observation = exc.observation
        updates: dict[str, Any] = {}
        if provider != "unknown":
            updates["provider"] = provider
        if operation != "unknown":
            updates["operation"] = operation
        if stage != "agent":
            updates["stage"] = stage
        if safe_context:
            updates["safe_context"] = {**observation.safe_context, **dict(safe_context)}
        return observation.model_copy(update=updates) if updates else observation

    status_code = getattr(getattr(exc, "response", None), "status_code", None)
    if status_code == 401:
        category, code, retryable = (
            FailureCategory.AUTHENTICATION,
            "provider_authentication",
            False,
        )
    elif status_code == 403:
        category, code, retryable = FailureCategory.AUTHORIZATION, "provider_authorization", False
    elif status_code == 408:
        category, code, retryable = FailureCategory.TIMEOUT, "provider_timeout", True
    elif status_code == 429:
        category, code, retryable = FailureCategory.RATE_LIMITED, "provider_rate_limited", True
    elif isinstance(status_code, int) and status_code >= 500:
        category, code, retryable = (
            FailureCategory.PROVIDER_UNAVAILABLE,
            "provider_unavailable",
            True,
        )
    elif isinstance(status_code, int) and 400 <= status_code < 500:
        category, code, retryable = FailureCategory.INVALID_INPUT, "provider_invalid_input", False
    elif isinstance(exc, httpx.TimeoutException):
        category, code, retryable = FailureCategory.TIMEOUT, "provider_timeout", True
    elif isinstance(exc, httpx.NetworkError):
        category, code, retryable = FailureCategory.NETWORK, "provider_network", True
    elif isinstance(exc, httpx.HTTPError):
        category, code, retryable = FailureCategory.NETWORK, "provider_network", True
    elif isinstance(exc, (ValueError, TypeError, KeyError, json.JSONDecodeError)):
        category, code, retryable = FailureCategory.PROVIDER_CONTRACT, "provider_contract", False
    else:
        category, code, retryable = FailureCategory.INTERNAL, "internal_error", False

    if code_override and _SAFE_CODE.fullmatch(code_override):
        code = code_override
        if code_override.startswith("persistence"):
            category = FailureCategory.PERSISTENCE
        elif code_override.startswith("routing"):
            category = FailureCategory.ROUTING
        elif code_override.startswith("invalid"):
            category = FailureCategory.INVALID_INPUT

    return FailureObservation(
        category=category,
        code=code,
        stage=stage,
        operation=operation,
        provider=provider,
        retryable=retryable,
        status_code=status_code if isinstance(status_code, int) else None,
        safe_context={
            **_safe_context(safe_context),
            **({"http_status": status_code} if status_code else {}),
        },
        provider_request_id=_provider_request_id(exc),
    )


def destination_observation(*, input_shape: str = "destination_text") -> FailureObservation:
    return FailureObservation(
        category=FailureCategory.DESTINATION_UNVERIFIED,
        code="destination_unverified",
        stage="provider",
        operation="destination_bounds",
        provider="google_places",
        retryable=False,
        safe_context={"input_shape": input_shape},
    )


def merge_observations(*groups: Any) -> list[FailureObservation]:
    """Deduplicate one request's causal chain without collapsing occurrences in storage."""

    result: list[FailureObservation] = []
    seen: set[tuple[str, str]] = set()
    for group in groups:
        if not group:
            continue
        if isinstance(group, FailureObservation):
            group = [group]
        for value in group:
            if not isinstance(value, FailureObservation):
                continue
            key = (value.fingerprint, value.code)
            if key not in seen:
                seen.add(key)
                result.append(value)
    return result


_PRIMARY_ORDER = {
    FailureCategory.DESTINATION_UNVERIFIED: 0,
    FailureCategory.AUTHENTICATION: 1,
    FailureCategory.AUTHORIZATION: 2,
    FailureCategory.CONFIGURATION: 3,
    FailureCategory.INVALID_INPUT: 4,
    FailureCategory.RATE_LIMITED: 5,
    FailureCategory.TIMEOUT: 6,
    FailureCategory.NETWORK: 7,
    FailureCategory.PROVIDER_UNAVAILABLE: 8,
    FailureCategory.PROVIDER_CONTRACT: 9,
    FailureCategory.ROUTING: 10,
    FailureCategory.PERSISTENCE: 11,
    FailureCategory.INTERNAL: 12,
}


def primary_observation(observations: list[FailureObservation]) -> FailureObservation | None:
    return min(observations, key=lambda item: _PRIMARY_ORDER[item.category], default=None)


def terminal_observation(
    observation: FailureObservation, *, provider: str, operation: str
) -> FailureObservation:
    """Create the final boundary fact after preserving the causal child."""

    return FailureObservation(
        category=observation.category,
        code="recommendation_failed",
        stage="agent",
        operation=operation,
        provider=provider,
        retryable=observation.retryable,
        status_code=observation.status_code,
        safe_context={"phase": "terminal"},
    )


def traveler_message(observation: FailureObservation, *, place_search: bool = True) -> str:
    if not place_search:
        return "Web research is unavailable right now. No plans were added."
    if observation.category is FailureCategory.DESTINATION_UNVERIFIED:
        return (
            "I couldn’t verify the destination city from your trip data. "
            "Tell me the city and country and I’ll try again."
        )
    if observation.category in {
        FailureCategory.PROVIDER_UNAVAILABLE,
        FailureCategory.RATE_LIMITED,
        FailureCategory.TIMEOUT,
        FailureCategory.NETWORK,
    }:
        return "Place search is temporarily unavailable. Try again shortly."
    if observation.category in {
        FailureCategory.CONFIGURATION,
        FailureCategory.AUTHENTICATION,
        FailureCategory.AUTHORIZATION,
    }:
        return "Place search isn’t configured correctly right now. No plans were added."
    return "I couldn’t use the place-search result. No plans were added."


__all__ = [
    "FailureAttributionError",
    "FailureCategory",
    "FailureObservation",
    "destination_observation",
    "merge_observations",
    "observation_from_exception",
    "primary_observation",
    "terminal_observation",
    "traveler_message",
]
