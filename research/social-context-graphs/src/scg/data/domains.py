"""Domain normalization kept separate from the first dataset adapter."""

import re
from typing import Any

import pandas as pd


def normalize_domain(
    value: Any, mapping: dict[str, str] | None = None, default: str = "unknown"
) -> str:
    text = str(value).strip().lower() if value is not None else ""
    text = re.sub(r"\s+", "_", text)
    if not text or text in {"nan", "none", "null"}:
        return default
    aliases = {
        str(key).strip().lower(): str(val).strip().lower() for key, val in (mapping or {}).items()
    }
    return aliases.get(text, text)


def attach_domains(
    ratings: pd.DataFrame,
    item_domains: pd.DataFrame,
    mapping: dict[str, str] | None = None,
    default: str = "unknown",
) -> pd.DataFrame:
    """Attach normalized item domains, falling back to the configured unknown domain."""

    result = ratings.copy()
    item_lookup: dict[str, Any] = {}
    if not item_domains.empty:
        item_lookup = dict(zip(item_domains["item_id"].astype(str), item_domains["domain_id"]))
    current = result.get("domain_id", pd.Series(default, index=result.index))
    result["domain_id"] = [
        normalize_domain(item_lookup.get(str(item_id), raw_domain), mapping, default)
        for item_id, raw_domain in zip(result["item_id"], current)
    ]
    return result


def domain_table(ratings: pd.DataFrame) -> pd.DataFrame:
    domains = sorted(str(value) for value in ratings["domain_id"].dropna().unique())
    return pd.DataFrame({"domain_id": domains, "label": domains})
