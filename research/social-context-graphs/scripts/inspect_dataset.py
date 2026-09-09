"""Inspect one local dataset through its canonical adapter."""

from __future__ import annotations

import argparse
import json
from collections import Counter, defaultdict
from statistics import median
from typing import Any

from _common import PROJECT_ROOT, project_path
from scg.config import load_config, setting
from scg.datasets import build_adapter, canonical_fingerprint, dataset_statistics
from scg.recommendation import temporal_user_splits


def _distribution(values: list[int]) -> dict[str, int | float | None]:
    if not values:
        return {"count": 0, "min": None, "median": None, "max": None}
    return {
        "count": len(values),
        "min": min(values),
        "median": float(median(values)),
        "max": max(values),
    }


def dataset_report(dataset: Any, min_interactions: int) -> dict[str, Any]:
    """Return comparable health and recommendation-readiness statistics."""

    interactions_by_user: Counter[str] = Counter()
    domain_counts: Counter[str] = Counter()
    domain_users: defaultdict[str, set[str]] = defaultdict(set)
    unknown_domain_interactions = 0
    for interaction in dataset.interactions:
        interactions_by_user[interaction.user_id] += 1
        domain_counts[interaction.domain_id] += 1
        domain_users[interaction.domain_id].add(interaction.user_id)
        unknown_domain_interactions += interaction.domain_id == "unknown"

    relationship_users: set[str] = set()
    degrees: Counter[str] = Counter()
    direction_counts: Counter[str] = Counter()
    for relationship in dataset.relationships:
        relationship_users.update((relationship.source_user_id, relationship.target_user_id))
        degrees[relationship.source_user_id] += 1
        degrees[relationship.target_user_id] += 1
        direction_counts["directed" if relationship.directed else "undirected"] += 1

    known_users = {user.user_id for user in dataset.users}
    interaction_users = set(interactions_by_user)
    splits = temporal_user_splits(dataset, min_interactions=min_interactions)
    domain_rows = [
        {
            "domain_id": domain_id,
            "interactions": domain_counts[domain_id],
            "users": len(domain_users[domain_id]),
        }
        for domain_id in sorted(domain_counts)
    ]
    return {
        "dataset_statistics": dataset_statistics(dataset),
        "dataset_fingerprint": canonical_fingerprint(dataset),
        "interaction_summary": {
            "users_with_interactions": len(interaction_users),
            "per_user": _distribution(
                [interactions_by_user.get(user_id, 0) for user_id in sorted(known_users)]
            ),
            "unknown_domain_interactions": unknown_domain_interactions,
            "domains": domain_rows,
        },
        "relationship_summary": {
            "users_with_relationships": len(relationship_users),
            "users_with_interactions_and_relationships": len(
                interaction_users & relationship_users
            ),
            "direction": dict(sorted(direction_counts.items())),
            "degree": _distribution([degrees.get(user_id, 0) for user_id in sorted(known_users)]),
        },
        "recommendation_readiness": {
            "min_interactions": min_interactions,
            "eligible_users": len(splits),
            "eligible_users_with_relationships": len(set(splits) & relationship_users),
        },
    }


def _print_report(report: dict[str, Any]) -> None:
    stats = report["dataset_statistics"]
    interactions = report["interaction_summary"]
    relationships = report["relationship_summary"]
    readiness = report["recommendation_readiness"]
    print(f"Dataset: {stats['dataset']} ({stats['dataset_version']})")
    print(
        f"Users: {stats['users']} | items: {stats['items']} | "
        f"interactions: {stats['interactions']} | relationships: {stats['relationships']}"
    )
    print(
        f"Interaction users: {interactions['users_with_interactions']} | "
        f"relationship users: {relationships['users_with_relationships']} | "
        f"eligible users: {readiness['eligible_users']}"
    )
    print(
        f"Catalog domains: {stats['domains']} | primary interaction domains: "
        f"{len(interactions['domains'])} | direction: {relationships['direction']}"
    )
    for domain in interactions["domains"]:
        print(
            f"  {domain['domain_id']}: {domain['interactions']} interactions, "
            f"{domain['users']} users"
        )
    print(f"Fingerprint: {report['dataset_fingerprint']}")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dataset", choices=("yelp", "douban", "epinions"), required=True)
    parser.add_argument("--input-dir", help="Dataset directory; defaults to data/raw/<dataset>")
    parser.add_argument("--min-interactions", type=int)
    parser.add_argument("--output", help="Optional JSON report path")
    args = parser.parse_args()

    config = load_config(PROJECT_ROOT)
    minimum = args.min_interactions
    if minimum is None:
        minimum = int(setting(config, "recommendation", "min_interactions", default=3))
    input_dir = project_path(args.input_dir, f"data/raw/{args.dataset}")
    dataset = build_adapter(args.dataset, input_dir, config).load()
    report = dataset_report(dataset, minimum)
    _print_report(report)
    if args.output:
        output = project_path(args.output, args.output)
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        print(f"Report: {output}")


if __name__ == "__main__":
    main()
