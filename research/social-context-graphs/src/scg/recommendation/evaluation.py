"""Top-K evaluation shared by every recommendation condition."""

from __future__ import annotations

import hashlib
import random
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass
from math import isfinite, log2
from typing import Any

import numpy as np

from scg.recommendation.engine import (
    CANDIDATE_SAMPLINGS,
    RECOMMENDATION_METHODS,
    RecommendationEngine,
    UserSplit,
    build_candidates,
)
from scg.schema import CanonicalDataset


@dataclass(frozen=True)
class RecommendationRecord:
    dataset: str
    method: str
    user_id: str
    target_item_id: str
    train_interaction_count: int
    candidate_count: int
    ranked_item_ids: tuple[str, ...]
    scores: dict[str, float]
    context_user_count: int | None = None
    metadata: dict[str, Any] | None = None

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def cold_start_cohort(interaction_count: int) -> str:
    if interaction_count <= 5:
        return "1-5"
    if interaction_count <= 20:
        return "6-20"
    if interaction_count <= 50:
        return "21-50"
    return "50+"


def _metric_summary(
    records: list[RecommendationRecord],
    dataset: CanonicalDataset,
    k: int,
    popularity_counts: dict[str, int] | None = None,
) -> dict[str, float]:
    if not records:
        return {
            f"recall@{k}": 0.0,
            f"precision@{k}": 0.0,
            f"ndcg@{k}": 0.0,
            f"hit_rate@{k}": 0.0,
            "mrr": 0.0,
            "catalog_coverage": 0.0,
            "novelty": 0.0,
            "diversity": 0.0,
        }
    hits = 0
    ndcg = 0.0
    reciprocal_rank = 0.0
    recommended: set[str] = set()
    pair_diversity: list[float] = []
    items = {item.item_id: item for item in dataset.items}
    for record in records:
        top = record.ranked_item_ids[:k]
        recommended.update(top)
        if record.target_item_id in top:
            hits += 1
            rank = top.index(record.target_item_id)
            ndcg += 1.0 / log2(rank + 2)
        if record.target_item_id in record.ranked_item_ids:
            reciprocal_rank += 1.0 / (record.ranked_item_ids.index(record.target_item_id) + 1)
        for left_index, left in enumerate(top):
            left_categories = set(items[left].categories)
            for right in top[left_index + 1 :]:
                right_categories = set(items[right].categories)
                union = left_categories | right_categories
                similarity = len(left_categories & right_categories) / len(union) if union else 0.0
                pair_diversity.append(1.0 - similarity)
    total = len(records)
    popularity = (
        Counter(popularity_counts)
        if popularity_counts is not None
        else Counter(interaction.item_id for interaction in dataset.interactions)
    )
    interaction_count = sum(popularity.values())
    novelty = sum(
        -log2((popularity[item_id] + 1) / (interaction_count + len(dataset.items)))
        for item_id in recommended
    ) / max(len(recommended), 1)
    return {
        f"recall@{k}": hits / total,
        f"precision@{k}": hits / (total * k),
        f"ndcg@{k}": ndcg / total,
        f"hit_rate@{k}": hits / total,
        "mrr": reciprocal_rank / total,
        "catalog_coverage": len(recommended) / max(len(dataset.items), 1),
        "novelty": novelty,
        "diversity": sum(pair_diversity) / len(pair_diversity) if pair_diversity else 0.0,
    }


def training_popularity(splits: dict[str, UserSplit]) -> dict[str, int]:
    """Count items only in training histories, excluding validation and test rows."""

    counts: Counter[str] = Counter()
    for split in splits.values():
        counts.update(interaction.item_id for interaction in split.train)
    return dict(counts)


def _user_metric(record: RecommendationRecord, k: int, metric: str) -> float:
    try:
        rank = record.ranked_item_ids.index(record.target_item_id)
    except ValueError:
        rank = None
    hit = rank is not None and rank < k
    if metric in {"hit_rate", "recall"}:
        return float(hit)
    if metric == "precision":
        return float(hit) / k
    if metric == "ndcg":
        return 1.0 / log2(rank + 2) if hit and rank is not None else 0.0
    if metric == "mrr":
        return 1.0 / (rank + 1) if rank is not None else 0.0
    raise ValueError(f"Unsupported paired metric: {metric}")


def _paired_statistics(
    deltas: list[float], seed: int, bootstrap_samples: int
) -> dict[str, Any]:
    if not deltas:
        return {
            "n": 0,
            "mean_difference": None,
            "bootstrap_95ci": None,
            "sign_flip_p": None,
            "cohen_dz": None,
        }
    if bootstrap_samples < 1:
        raise ValueError("bootstrap_samples must be positive")
    values = np.asarray(deltas, dtype=float)
    mean_difference = float(values.mean())
    rng = np.random.default_rng(seed)
    bootstrap_means = np.empty(bootstrap_samples, dtype=float)
    sign_flip_means = np.empty(bootstrap_samples, dtype=float)
    for index in range(bootstrap_samples):
        bootstrap_means[index] = float(
            values[rng.integers(0, len(values), size=len(values))].mean()
        )
        signs = rng.choice(np.array((-1.0, 1.0)), size=len(values))
        sign_flip_means[index] = float((values * signs).mean())
    standard_deviation = float(values.std(ddof=1)) if len(values) > 1 else 0.0
    cohen_dz = mean_difference / standard_deviation if standard_deviation else None
    sign_flip_p = (
        1.0
        if mean_difference == 0.0
        else float(
            (np.count_nonzero(np.abs(sign_flip_means) >= abs(mean_difference)) + 1)
            / (bootstrap_samples + 1)
        )
    )
    return {
        "n": len(deltas),
        "mean_difference": mean_difference,
        "bootstrap_95ci": [
            float(np.percentile(bootstrap_means, 2.5)),
            float(np.percentile(bootstrap_means, 97.5)),
        ],
        "sign_flip_p": sign_flip_p,
        "cohen_dz": cohen_dz,
    }


def paired_method_comparisons(
    records: list[RecommendationRecord],
    methods: tuple[str, ...],
    k_values: tuple[int, ...],
    seed: int = 42,
    bootstrap_samples: int = 1000,
    reference_method: str = "relationship_aware",
) -> dict[str, Any]:
    """Compare methods on the same users; positive means the reference is better."""

    by_method: dict[str, dict[str, RecommendationRecord]] = defaultdict(dict)
    for record in records:
        by_method[record.method][record.user_id] = record
    reference = by_method.get(reference_method, {})
    comparisons: dict[str, Any] = {}
    for method in methods:
        if method == reference_method or method not in by_method:
            continue
        common_users = sorted(set(reference) & set(by_method[method]))
        metric_values: dict[str, Any] = {}
        for k in sorted(set(k_values)):
            for metric in ("hit_rate", "ndcg", "mrr"):
                deltas = [
                    _user_metric(reference[user_id], k, metric)
                    - _user_metric(by_method[method][user_id], k, metric)
                    for user_id in common_users
                ]
                metric_values[f"{metric}@{k}" if metric != "mrr" else metric] = (
                    _paired_statistics(
                        deltas,
                        seed=int.from_bytes(
                            hashlib.sha256(
                                f"{seed}:{reference_method}:{method}:{metric}:{k}".encode()
                            ).digest()[:8],
                            "big",
                        ),
                        bootstrap_samples=bootstrap_samples,
                    )
                )
        comparisons[f"{reference_method}_minus_{method}"] = {
            "reference_method": reference_method,
            "comparison_method": method,
            "user_count": len(common_users),
            "metrics": metric_values,
        }
    return {
        "reference_method": reference_method,
        "bootstrap_samples": bootstrap_samples,
        "comparisons": comparisons,
    }


def audit_recommendation_records(
    dataset: CanonicalDataset,
    splits: dict[str, UserSplit],
    records: list[RecommendationRecord],
) -> dict[str, Any]:
    """Check structural leakage and pairing invariants before results are interpreted."""

    known_items = {item.item_id for item in dataset.items}
    by_user: dict[str, dict[str, RecommendationRecord]] = defaultdict(dict)
    checks = {
        "target_in_training": 0,
        "validation_in_candidates": 0,
        "training_in_candidates": 0,
        "unknown_candidate": 0,
        "duplicate_candidate": 0,
        "non_finite_score": 0,
        "candidate_set_mismatch": 0,
        "method_user_set_mismatch": 0,
        "random_context_mismatch": 0,
        "missing_train_only_scope": 0,
    }
    for record in records:
        by_user[record.user_id][record.method] = record
        split = splits.get(record.user_id)
        if split is None:
            checks["unknown_candidate"] += 1
            continue
        candidates = list(record.ranked_item_ids)
        candidate_set = set(candidates)
        if split.test.item_id in {item.item_id for item in split.train}:
            checks["target_in_training"] += 1
        if split.validation and split.validation.item_id in candidate_set:
            checks["validation_in_candidates"] += 1
        if candidate_set & {item.item_id for item in split.train}:
            checks["training_in_candidates"] += 1
        checks["unknown_candidate"] += len(candidate_set - known_items)
        checks["duplicate_candidate"] += len(candidates) - len(candidate_set)
        checks["non_finite_score"] += sum(
            not isfinite(float(score)) for score in record.scores.values()
        )
        if record.metadata is None or record.metadata.get("model_fit_scope") != "train_only":
            checks["missing_train_only_scope"] += 1

    for user_records in by_user.values():
        candidate_sets = {tuple(sorted(record.ranked_item_ids)) for record in user_records.values()}
        checks["candidate_set_mismatch"] += max(len(candidate_sets) - 1, 0)
        user_sets = {
            method: set(record.user_id for record in records if record.method == method)
            for method in user_records
        }
        if user_sets and len({tuple(sorted(values)) for values in user_sets.values()}) > 1:
            checks["method_user_set_mismatch"] += 1
        direct = user_records.get("direct_social_neighbors")
        random_users = user_records.get("random_users")
        if direct and random_users and direct.context_user_count != random_users.context_user_count:
            checks["random_context_mismatch"] += 1
    return {
        "status": "PASS" if not any(checks.values()) else "FAIL",
        "record_count": len(records),
        "user_count": len(by_user),
        "methods": sorted({record.method for record in records}),
        "checks": checks,
        "interpretation": (
            "Structural leakage and pairing checks passed; this does not establish causal "
            "unbiasedness or cross-dataset generalization."
        ),
    }


def evaluate_recommendations(
    dataset: CanonicalDataset,
    splits: dict[str, UserSplit],
    engine: RecommendationEngine,
    methods: tuple[str, ...] = RECOMMENDATION_METHODS,
    k_values: tuple[int, ...] = (5, 10, 20),
    candidate_count: int = 50,
    seed: int = 42,
    max_users: int | None = None,
    bootstrap_samples: int = 1000,
    negative_sampling: str = "popularity",
) -> tuple[dict[str, Any], list[RecommendationRecord]]:
    """Generate paired recommendations and aggregate standard ranking metrics."""

    unknown = set(methods) - set(RECOMMENDATION_METHODS)
    if unknown:
        raise ValueError(f"Unsupported recommendation methods: {sorted(unknown)}")
    if not k_values or any(k < 1 for k in k_values):
        raise ValueError("k_values must contain positive integers")
    if negative_sampling not in CANDIDATE_SAMPLINGS:
        raise ValueError(f"Unsupported negative sampling: {negative_sampling}")
    user_ids = sorted(splits)
    if max_users is not None:
        if max_users < 1:
            raise ValueError("max_users must be positive")
        rng = random.Random(f"{seed}:evaluation-users")
        rng.shuffle(user_ids)
        user_ids = sorted(user_ids[:max_users])
    records: list[RecommendationRecord] = []
    train_popularity = training_popularity(splits)
    for user_id in user_ids:
        split = splits[user_id]
        candidates = build_candidates(
            dataset,
            split,
            candidate_count,
            seed,
            dict(train_popularity),
            negative_sampling=negative_sampling,
        )
        for method in methods:
            scores, metadata = engine.score_candidates(user_id, candidates, method)
            ranked = tuple(sorted(candidates, key=lambda item_id: (-scores[item_id], item_id)))
            records.append(
                RecommendationRecord(
                    dataset=dataset.dataset_id,
                    method=method,
                    user_id=user_id,
                    target_item_id=split.test.item_id,
                    train_interaction_count=len(split.train),
                    candidate_count=len(candidates),
                    ranked_item_ids=ranked,
                    scores=scores,
                    context_user_count=(
                        int(metadata["context_user_count"])
                        if metadata.get("context_user_count") is not None
                        else None
                    ),
                    metadata={
                        "model_fit_scope": "train_only",
                        "candidate_popularity_scope": (
                            "train_only" if negative_sampling == "popularity" else "not_used"
                        ),
                        "negative_sampling": negative_sampling,
                    },
                )
            )

    by_method: dict[str, list[RecommendationRecord]] = {
        method: [record for record in records if record.method == method] for method in methods
    }
    metrics: dict[str, Any] = {}
    for method, method_records in by_method.items():
        cohorts: dict[str, list[RecommendationRecord]] = {}
        for record in method_records:
            cohorts.setdefault(cold_start_cohort(record.train_interaction_count), []).append(record)
        metrics[method] = {
            "user_count": len(method_records),
            "metrics": {
                str(k): _metric_summary(method_records, dataset, k, train_popularity)
                for k in sorted(set(k_values))
            },
            "cold_start": {
                cohort: {
                    "user_count": len(values),
                    "metrics": {
                        str(k): _metric_summary(values, dataset, k, train_popularity)
                        for k in sorted(set(k_values))
                    },
                }
                for cohort, values in sorted(cohorts.items())
            },
        }
    return {
        "dataset": dataset.dataset_id,
        "dataset_version": dataset.dataset_version,
        "user_count": len(user_ids),
        "candidate_count": candidate_count,
        "negative_sampling": negative_sampling,
        "k_values": sorted(set(k_values)),
        "methods": metrics,
        "paired_comparisons": paired_method_comparisons(
            records,
            methods,
            tuple(k_values),
            seed=seed,
            bootstrap_samples=bootstrap_samples,
        ),
        "leakage_audit": audit_recommendation_records(dataset, splits, records),
    }, records


def summarize_recommendation_records(
    dataset: CanonicalDataset,
    records: list[RecommendationRecord],
    k_values: tuple[int, ...] = (5, 10, 20),
    popularity_counts: dict[str, int] | None = None,
) -> dict[str, Any]:
    """Aggregate already-generated recommendations, including LLM rerankers."""

    by_method: dict[str, list[RecommendationRecord]] = {}
    for record in records:
        by_method.setdefault(record.method, []).append(record)
    return {
        "dataset": dataset.dataset_id,
        "dataset_version": dataset.dataset_version,
        "user_count": len({record.user_id for record in records}),
        "k_values": sorted(set(k_values)),
        "methods": {
            method: {
                "user_count": len(values),
                "metrics": {
                    str(k): _metric_summary(values, dataset, k, popularity_counts)
                    for k in sorted(set(k_values))
                },
                "cold_start": {
                    cohort: {
                        "user_count": len(cohort_values),
                        "metrics": {
                            str(k): _metric_summary(cohort_values, dataset, k, popularity_counts)
                            for k in sorted(set(k_values))
                        },
                    }
                    for cohort, cohort_values in _group_cohorts(values).items()
                },
            }
            for method, values in sorted(by_method.items())
        },
    }


def _group_cohorts(
    records: list[RecommendationRecord],
) -> dict[str, list[RecommendationRecord]]:
    cohorts: dict[str, list[RecommendationRecord]] = {}
    for record in records:
        cohorts.setdefault(cold_start_cohort(record.train_interaction_count), []).append(record)
    return dict(sorted(cohorts.items()))
