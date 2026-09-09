"""Domain-conditioned relationship metrics for observed social pairs."""

import hashlib
import json
import math
from typing import Any

import numpy as np
import pandas as pd

from scg.config import setting

PAIR_METRIC_COLUMNS = [
    "source_user_id",
    "target_user_id",
    "domain_id",
    "support_count",
    "correlation",
    "mae",
    "evidence_event_ids",
    "valid_from",
    "valid_to",
]


def canonical_pair(first: str, second: str) -> tuple[str, str]:
    return tuple(sorted((str(first), str(second))))  # type: ignore[return-value]


def confidence(support_count: int, k: float = 5.0) -> float:
    """Return evidence confidence separately from the affinity score."""

    if support_count < 0 or k <= 0:
        raise ValueError("support_count must be non-negative and k must be positive")
    return float(1.0 - math.exp(-support_count / k))


def pearson_similarity(left: np.ndarray, right: np.ndarray) -> float:
    if len(left) < 2 or np.std(left) == 0 or np.std(right) == 0:
        return 0.0
    value = float(np.corrcoef(left, right)[0, 1])
    return 0.0 if not math.isfinite(value) else value


def cosine_similarity(left: np.ndarray, right: np.ndarray) -> float:
    denominator = float(np.linalg.norm(left) * np.linalg.norm(right))
    return 0.0 if denominator == 0 else float(np.dot(left, right) / denominator)


def mean_absolute_rating_difference(
    left: np.ndarray, right: np.ndarray, rating_scale: float = 4.0
) -> float:
    if rating_scale <= 0:
        raise ValueError("rating_scale must be positive")
    return float(np.clip(1.0 - np.mean(np.abs(left - right)) / rating_scale, -1.0, 1.0))


def _score(
    left: np.ndarray,
    right: np.ndarray,
    method: str,
    shrinkage: float,
    rating_scale: float,
) -> tuple[float, float, float]:
    correlation = pearson_similarity(left, right)
    mae = float(np.mean(np.abs(left - right)))
    if method == "pearson":
        affinity = correlation
    elif method == "shrunk_pearson":
        if shrinkage < 0:
            raise ValueError("affinity.lambda must be non-negative")
        affinity = len(left) / (len(left) + shrinkage) * correlation
    elif method == "cosine":
        affinity = cosine_similarity(left, right)
    elif method == "mean_absolute_rating_difference":
        affinity = mean_absolute_rating_difference(left, right, rating_scale)
    else:
        raise ValueError(f"Unsupported affinity method: {method}")
    return float(affinity), correlation, mae


def _rating_lookup(
    ratings: pd.DataFrame,
) -> dict[tuple[str, str], dict[str, tuple[float, str, int | None]]]:
    lookup: dict[tuple[str, str], dict[str, tuple[float, str, int | None]]] = {}
    for row in ratings.itertuples(index=False):
        timestamp = None if pd.isna(row.timestamp) else int(row.timestamp)
        lookup.setdefault((str(row.user_id), str(row.domain_id)), {})[str(row.item_id)] = (
            float(row.rating),
            str(row.event_id),
            timestamp,
        )
    return lookup


def compute_pair_metrics(ratings: pd.DataFrame, social_edges: pd.DataFrame) -> pd.DataFrame:
    """Calculate overlap, correlation, and MAE for every social pair/domain."""

    lookup = _rating_lookup(ratings)
    pairs = {
        canonical_pair(row.source_user_id, row.target_user_id)
        for row in social_edges.itertuples(index=False)
        if str(row.source_user_id) != str(row.target_user_id)
    }
    domains = sorted(str(domain) for domain in ratings["domain_id"].dropna().unique())
    records: list[dict[str, Any]] = []
    for source_user_id, target_user_id in sorted(pairs):
        for domain_id in domains:
            left = lookup.get((source_user_id, domain_id), {})
            right = lookup.get((target_user_id, domain_id), {})
            common_items = sorted(set(left).intersection(right))
            if not common_items:
                continue
            left_values = np.array([left[item][0] for item in common_items], dtype=float)
            right_values = np.array([right[item][0] for item in common_items], dtype=float)
            evidence_ids = sorted(
                {left[item][1] for item in common_items}.union(
                    right[item][1] for item in common_items
                )
            )
            timestamps = [
                value
                for item in common_items
                for value in (left[item][2], right[item][2])
                if value is not None
            ]
            records.append(
                {
                    "source_user_id": source_user_id,
                    "target_user_id": target_user_id,
                    "domain_id": domain_id,
                    "support_count": len(common_items),
                    "correlation": pearson_similarity(left_values, right_values),
                    "mae": float(np.mean(np.abs(left_values - right_values))),
                    "evidence_event_ids": json.dumps(evidence_ids),
                    "valid_from": min(timestamps) if timestamps else None,
                    "valid_to": max(timestamps) if timestamps else None,
                }
            )
    return pd.DataFrame(records, columns=PAIR_METRIC_COLUMNS)


def compute_affinities(
    ratings: pd.DataFrame,
    social_edges: pd.DataFrame,
    config: dict[str, Any],
) -> pd.DataFrame:
    """Build derived, domain-conditioned SCG edges from explicit social pairs."""

    method = str(setting(config, "affinity", "method", default="shrunk_pearson"))
    shrinkage = float(setting(config, "affinity", "lambda", default=5.0))
    confidence_k = float(setting(config, "affinity", "confidence_k", default=5.0))
    rating_scale = float(setting(config, "affinity", "rating_scale", default=4.0))
    minimum = int(setting(config, "affinity", "min_common_items", default=1))
    metrics = compute_pair_metrics(ratings, social_edges)
    lookup = _rating_lookup(ratings)
    if metrics.empty:
        return pd.DataFrame(
            columns=[
                "relationship_id",
                "source_user_id",
                "target_user_id",
                "relation_type",
                "domain_id",
                "affinity",
                "confidence",
                "support_count",
                "correlation",
                "mae",
                "valid_from",
                "valid_to",
                "evidence_event_ids",
                "provenance",
                "derivation_method",
            ]
        )
    records: list[dict[str, Any]] = []
    for row in metrics.itertuples(index=False):
        if row.support_count < minimum:
            continue
        # The metrics table already has the correlation/MAE, but the selected
        # method needs the common vectors for cosine and MAE-derived affinity.
        left_lookup = lookup[(str(row.source_user_id), str(row.domain_id))]
        right_lookup = lookup[(str(row.target_user_id), str(row.domain_id))]
        evidence_ids = json.loads(row.evidence_event_ids)
        item_ids = sorted(
            set(left_lookup).intersection(right_lookup),
            key=lambda item: (left_lookup[item][1], item),
        )
        left = np.array([left_lookup[item][0] for item in item_ids], dtype=float)
        right = np.array([right_lookup[item][0] for item in item_ids], dtype=float)
        affinity, correlation, mae = _score(left, right, method, shrinkage, rating_scale)
        identity = f"{row.source_user_id}|{row.target_user_id}|{row.domain_id}|{method}"
        relationship_id = f"derived_{hashlib.sha1(identity.encode()).hexdigest()[:12]}"
        records.append(
            {
                "relationship_id": relationship_id,
                "source_user_id": row.source_user_id,
                "target_user_id": row.target_user_id,
                "relation_type": "behavioral_affinity",
                "domain_id": row.domain_id,
                "affinity": affinity,
                "confidence": confidence(int(row.support_count), confidence_k),
                "support_count": int(row.support_count),
                "correlation": correlation,
                "mae": mae,
                "valid_from": row.valid_from,
                "valid_to": row.valid_to,
                "evidence_event_ids": json.dumps(evidence_ids),
                "provenance": "derived",
                "derivation_method": method,
                "metadata": json.dumps({"symmetric": True, "rating_mae": mae}),
            }
        )
    return (
        pd.DataFrame(records)
        .sort_values(["source_user_id", "target_user_id", "domain_id"], kind="mergesort")
        .reset_index(drop=True)
    )
