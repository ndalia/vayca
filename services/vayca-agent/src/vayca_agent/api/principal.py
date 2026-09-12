"""Short-lived signed principal assertions for private service calls."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any
from uuid import UUID, uuid4

MAX_ASSERTION_BYTES = 4096
MAX_TTL_SECONDS = 300


class PrincipalAssertionError(ValueError):
    """The request did not contain a valid service-issued principal."""


@dataclass(frozen=True, slots=True)
class Principal:
    """Authenticated tenant and user identity carried by an assertion."""

    tenant_id: UUID
    user_id: UUID


def _encode(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode("ascii")


def _decode(value: str) -> bytes:
    try:
        encoded = value.encode("ascii")
        return base64.b64decode(encoded + b"=" * (-len(encoded) % 4), altchars=b"-_", validate=True)
    except (ValueError, UnicodeEncodeError) as exc:
        raise PrincipalAssertionError("invalid principal assertion encoding") from exc


def create_principal_assertion(
    *,
    tenant_id: UUID,
    user_id: UUID,
    secret: str,
    ttl_seconds: int = 60,
    now: int | None = None,
    audience: str = "vayca-agent",
) -> str:
    """Create the token a trusted gateway sends to the private agent API."""

    if not secret.strip():
        raise ValueError("principal assertion secret is required")
    if not 1 <= ttl_seconds <= MAX_TTL_SECONDS:
        raise ValueError("principal assertion TTL is outside the allowed range")
    issued_at = int(time.time()) if now is None else now
    payload = {
        "aud": audience,
        "exp": issued_at + ttl_seconds,
        "iat": issued_at,
        "jti": str(uuid4()),
        "tenant_id": str(tenant_id),
        "user_id": str(user_id),
    }
    encoded_payload = _encode(
        json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    )
    signature = hmac.new(secret.encode("utf-8"), encoded_payload.encode("ascii"), hashlib.sha256)
    return f"v1.{encoded_payload}.{_encode(signature.digest())}"


def verify_principal_assertion(
    token: str,
    *,
    secret: str,
    now: int | None = None,
    audience: str = "vayca-agent",
    clock_skew_seconds: int = 30,
) -> Principal:
    """Verify signature, audience, lifetime, and UUID claims before scoping a request."""

    if not secret.strip() or not token or len(token.encode("utf-8")) > MAX_ASSERTION_BYTES:
        raise PrincipalAssertionError("invalid principal assertion")
    parts = token.split(".")
    if len(parts) != 3 or parts[0] != "v1":
        raise PrincipalAssertionError("invalid principal assertion")
    payload_part, signature_part = parts[1:]
    payload_bytes = _decode(payload_part)
    supplied_signature = _decode(signature_part)
    expected_signature = hmac.new(
        secret.encode("utf-8"), payload_part.encode("ascii"), hashlib.sha256
    ).digest()
    if not hmac.compare_digest(supplied_signature, expected_signature):
        raise PrincipalAssertionError("invalid principal assertion signature")
    try:
        payload: Mapping[str, Any] = json.loads(payload_bytes)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise PrincipalAssertionError("invalid principal assertion payload") from exc
    if not isinstance(payload, Mapping):
        raise PrincipalAssertionError("invalid principal assertion payload")
    if payload.get("aud") != audience:
        raise PrincipalAssertionError("invalid principal assertion audience")
    issued_at = payload.get("iat")
    expires_at = payload.get("exp")
    if not all(
        isinstance(value, int) and not isinstance(value, bool) for value in (issued_at, expires_at)
    ):
        raise PrincipalAssertionError("invalid principal assertion timestamps")
    if expires_at <= issued_at or expires_at - issued_at > MAX_TTL_SECONDS:
        raise PrincipalAssertionError("invalid principal assertion lifetime")
    current_time = int(time.time()) if now is None else now
    if (
        issued_at > current_time + clock_skew_seconds
        or expires_at < current_time - clock_skew_seconds
    ):
        raise PrincipalAssertionError("expired principal assertion")
    try:
        tenant_id = UUID(str(payload["tenant_id"]))
        user_id = UUID(str(payload["user_id"]))
    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        raise PrincipalAssertionError("invalid principal assertion identity") from exc
    return Principal(tenant_id=tenant_id, user_id=user_id)
