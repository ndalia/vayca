"""Human-readable and machine-readable Phase I viability summaries."""

import json
from collections import defaultdict
from typing import Any

import pandas as pd

from scg.config import setting
from scg.graph.affinity import canonical_pair
from scg.schema import EgoWorld


def _pair_domain_counts(metrics: pd.DataFrame, thresholds: list[int]) -> dict[str, dict[str, int]]:
    if metrics.empty:
        return {}
    result: dict[str, dict[str, int]] = {}
    for domain_id in sorted(str(value) for value in metrics["domain_id"].unique()):
        domain_rows = metrics[metrics["domain_id"] == domain_id]
        result[domain_id] = {
            str(threshold): int((domain_rows["support_count"] >= threshold).sum())
            for threshold in thresholds
        }
    return result


def _cross_domain_counts(
    affinities: pd.DataFrame, thresholds: list[int], gaps: list[float]
) -> dict[str, dict[str, int]]:
    by_pair: dict[tuple[str, str], list[Any]] = defaultdict(list)
    for row in affinities.itertuples(index=False):
        by_pair[canonical_pair(row.source_user_id, row.target_user_id)].append(row)
    result: dict[str, dict[str, int]] = {}
    for threshold in thresholds:
        counts: dict[str, int] = {}
        for gap in gaps:
            qualifying: set[tuple[str, str]] = set()
            for pair, rows in by_pair.items():
                for left_index, left in enumerate(rows):
                    for right in rows[left_index + 1 :]:
                        if (
                            min(left.support_count, right.support_count) >= threshold
                            and abs(left.affinity - right.affinity) >= gap
                        ):
                            qualifying.add(pair)
            counts[str(gap)] = len(qualifying)
        result[str(threshold)] = counts
    return result


def build_viability_stats(
    ratings: pd.DataFrame,
    social_edges: pd.DataFrame,
    metrics: pd.DataFrame,
    affinities: pd.DataFrame,
    worlds: list[EgoWorld],
    benchmark_stats: dict[str, Any],
    config: dict[str, Any],
    source_label: str,
    dataset_fingerprint: str,
) -> dict[str, Any]:
    """Measure whether a dataset can support the central cross-domain experiment."""

    overlap_thresholds = [
        int(value)
        for value in setting(config, "viability", "overlap_thresholds", default=[2, 3, 5, 10])
    ]
    gaps = [
        float(value)
        for value in setting(config, "viability", "affinity_gaps", default=[0.2, 0.3, 0.4, 0.5])
    ]
    ratings_per_user = (
        ratings.groupby("user_id").size() if not ratings.empty else pd.Series(dtype=float)
    )
    degree: dict[str, set[str]] = defaultdict(set)
    for row in social_edges.itertuples(index=False):
        degree[str(row.source_user_id)].add(str(row.target_user_id))
        degree[str(row.target_user_id)].add(str(row.source_user_id))
    timestamps = ratings["timestamp"].dropna() if "timestamp" in ratings else pd.Series(dtype=float)
    users_per_domain = {
        str(domain): int(ratings.loc[ratings["domain_id"] == domain, "user_id"].nunique())
        for domain in sorted(ratings["domain_id"].unique())
    }
    social_users_per_domain: dict[str, int] = {}
    for domain in sorted(str(value) for value in metrics["domain_id"].unique()):
        rows = metrics[metrics["domain_id"] == domain]
        users = set(rows["source_user_id"].astype(str)).union(rows["target_user_id"].astype(str))
        social_users_per_domain[domain] = len(users)

    cross_counts = _cross_domain_counts(affinities, overlap_thresholds, gaps)
    overlapping_pairs = metrics[["source_user_id", "target_user_id"]].drop_duplicates()
    grouped: dict[tuple[str, str], list[Any]] = defaultdict(list)
    for row in affinities.itertuples(index=False):
        grouped[canonical_pair(row.source_user_id, row.target_user_id)].append(row)
    examples: list[dict[str, Any]] = []
    for pair, rows in grouped.items():
        for left_index, left in enumerate(rows):
            for right in rows[left_index + 1 :]:
                examples.append(
                    {
                        "source_user_id": pair[0],
                        "target_user_id": pair[1],
                        "domain_a": left.domain_id,
                        "affinity_a": float(left.affinity),
                        "support_a": int(left.support_count),
                        "domain_b": right.domain_id,
                        "affinity_b": float(right.affinity),
                        "support_b": int(right.support_count),
                        "absolute_gap": float(abs(left.affinity - right.affinity)),
                    }
                )
    strongest_examples = sorted(
        examples, key=lambda row: (-row["absolute_gap"], row["source_user_id"])
    )[:10]
    high_threshold = str(max(overlap_thresholds)) if overlap_thresholds else "10"
    high_gap = str(max(gaps)) if gaps else "0.5"
    high_count = cross_counts.get(high_threshold, {}).get(high_gap, 0)
    if not ratings.size or not worlds:
        recommendation = "NO-GO"
    elif source_label == "synthetic_fixture" or high_count == 0:
        recommendation = "PROMISING BUT NEEDS ADJUSTMENT"
    else:
        recommendation = "GO"
    return {
        "source": source_label,
        "dataset_fingerprint": dataset_fingerprint,
        "dataset_health": {
            "users": int(ratings["user_id"].nunique()),
            "items": int(ratings["item_id"].nunique()),
            "interactions": int(len(ratings)),
            "explicit_social_edges": int(len(social_edges)),
            "domains": int(ratings["domain_id"].nunique()),
            "ratings_per_domain": {
                str(domain): int(count)
                for domain, count in ratings["domain_id"].value_counts().sort_index().items()
            },
            "median_ratings_per_user": float(ratings_per_user.median())
            if not ratings_per_user.empty
            else 0.0,
            "median_social_degree": float(
                pd.Series([len(values) for values in degree.values()]).median()
            )
            if degree
            else 0.0,
        },
        "domain_coverage": {
            "users_per_domain": users_per_domain,
            "social_users_per_domain": social_users_per_domain,
        },
        "timestamp_coverage": {
            "interactions_with_timestamp": int(timestamps.notna().sum()),
            "coverage_ratio": float(timestamps.notna().mean()) if len(ratings) else 0.0,
            "min": int(timestamps.min()) if not timestamps.empty else None,
            "max": int(timestamps.max()) if not timestamps.empty else None,
        },
        "social_overlap": {
            "pairs_with_any_overlap": int(len(overlapping_pairs)),
            "by_domain": _pair_domain_counts(metrics, overlap_thresholds),
            "thresholds": overlap_thresholds,
        },
        "cross_domain_evidence": {
            "counts_by_minimum_overlap_and_gap": cross_counts,
            "strongest_examples": strongest_examples,
        },
        "ego_worlds": {"qualifying_worlds": len(worlds)},
        "benchmark_potential": benchmark_stats,
        "recommendation": recommendation,
        "affinity_rows": int(len(affinities)),
    }


def viability_markdown(stats: dict[str, Any], run_id: str | None = None) -> str:
    health = stats["dataset_health"]
    coverage = stats["timestamp_coverage"]
    benchmark = stats["benchmark_potential"]
    cross = stats["cross_domain_evidence"]["counts_by_minimum_overlap_and_gap"]
    lines = [
        "# Social Context Graph data viability",
        "",
        f"- Source: `{stats['source']}`",
        f"- Dataset fingerprint: `{stats['dataset_fingerprint']}`",
        f"- Run: `{run_id or 'standalone'}`",
        "",
        "## Dataset health",
        "",
        f"{health['users']} users, {health['items']} items, {health['interactions']} interactions, "
        f"{health['explicit_social_edges']} explicit social edges, and "
        f"{health['domains']} domains.",
        f"Median ratings per user: {health['median_ratings_per_user']:.1f}; "
        f"median social degree: {health['median_social_degree']:.1f}.",
        "",
        "## Domain coverage",
        "",
        "| Domain | Ratings | Users | Social users |",
        "|---|---:|---:|---:|",
    ]
    for domain, count in health["ratings_per_domain"].items():
        lines.append(
            f"| {domain} | {count} | "
            f"{stats['domain_coverage']['users_per_domain'].get(domain, 0)} | "
            f"{stats['domain_coverage']['social_users_per_domain'].get(domain, 0)} |"
        )
    lines.extend(
        [
            "",
            "## Social overlap",
            "",
            "Pair counts by domain and minimum commonly rated items:",
            "",
            "```json",
            json.dumps(stats["social_overlap"]["by_domain"], indent=2, sort_keys=True),
            "```",
            "",
            "## Cross-domain evidence",
            "",
            "Pair counts where the absolute affinity gap meets each threshold:",
            "",
            "```json",
            json.dumps(cross, indent=2, sort_keys=True),
            "```",
            "",
            "## Temporal coverage",
            "",
            f"{coverage['interactions_with_timestamp']} interactions have timestamps "
            f"({coverage['coverage_ratio']:.1%}); range: {coverage['min']} to {coverage['max']}.",
            "",
            "## Ego-world availability",
            "",
            f"Qualifying deterministic ego worlds: {stats['ego_worlds']['qualifying_worlds']}.",
            "",
            "## Benchmark potential",
            "",
            "```json",
            json.dumps(benchmark, indent=2, sort_keys=True),
            "```",
            "",
            "## Recommendation",
            "",
            f"**{stats['recommendation']}** — this result is based on "
            "the measured statistics above. "
            "The committed Phase I fixture is synthetic; run the same pipeline after placing "
            "real Epinions files "
            "to make a dataset-level decision.",
            "",
        ]
    )
    return "\n".join(lines)
