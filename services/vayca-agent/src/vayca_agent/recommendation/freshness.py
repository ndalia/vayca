"""Version-controlled provider evidence freshness policy."""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from functools import lru_cache
from pathlib import Path

from .models import EvidenceFreshnessPolicy

_POLICY_PATH = Path(__file__).resolve().parents[1] / "recommendation_policies" / "freshness.json"


@lru_cache(maxsize=1)
def load_freshness_policies() -> tuple[EvidenceFreshnessPolicy, ...]:
    try:
        raw = json.loads(_POLICY_PATH.read_text())
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError("recommendation freshness policy is unavailable") from exc
    if not isinstance(raw, list):
        raise ValueError("recommendation freshness policy must be a list")
    policies = tuple(EvidenceFreshnessPolicy.model_validate(item) for item in raw)
    keys = [(item.provider, item.signal_type, item.category) for item in policies]
    if len(keys) != len(set(keys)):
        raise ValueError("recommendation freshness policy contains duplicate rules")
    return policies


def evidence_expires_at(
    provider: str,
    signal_type: str,
    category: str,
    observed_at: datetime,
) -> datetime:
    policies = load_freshness_policies()
    matches = [
        policy
        for policy in policies
        if policy.provider == provider
        and policy.signal_type.casefold() == signal_type.casefold()
        and policy.category in {category, "*"}
    ]
    policy = next((item for item in matches if item.category == category), None)
    policy = policy or next((item for item in matches if item.category == "*"), None)
    ttl = policy.ttl_seconds if policy is not None else 86_400
    return observed_at + timedelta(seconds=ttl)


__all__ = ["evidence_expires_at", "load_freshness_policies"]
