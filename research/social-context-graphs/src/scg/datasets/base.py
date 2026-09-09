"""Shared adapter protocol and validation for recommendation datasets."""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from typing import Any, Protocol

import pandas as pd

from scg.schema import CanonicalDataset, Domain


class DatasetAdapter(Protocol):
    dataset_id: str

    def load(self) -> CanonicalDataset:
        """Load and normalize one dataset into canonical records."""


def validate_canonical_dataset(dataset: CanonicalDataset) -> CanonicalDataset:
    """Fail fast on broken references before recommendation code sees a dataset."""

    user_ids = [user.user_id for user in dataset.users]
    item_ids = [item.item_id for item in dataset.items]
    event_ids = [interaction.event_id for interaction in dataset.interactions]
    relationship_ids = [relationship.relationship_id for relationship in dataset.relationships]
    for values, label in (
        (user_ids, "user"),
        (item_ids, "item"),
        (event_ids, "event"),
        (relationship_ids, "relationship"),
    ):
        if len(values) != len(set(values)):
            raise ValueError(f"duplicate {label} id in {dataset.dataset_id}")
    known_users = set(user_ids)
    known_items = set(item_ids)
    for interaction in dataset.interactions:
        if interaction.user_id not in known_users or interaction.item_id not in known_items:
            raise ValueError(f"interaction references unknown record: {interaction.event_id}")
    for relationship in dataset.relationships:
        if (
            relationship.source_user_id not in known_users
            or relationship.target_user_id not in known_users
        ):
            raise ValueError(
                f"relationship references unknown user: {relationship.relationship_id}"
            )
        if relationship.source_user_id == relationship.target_user_id:
            raise ValueError(f"self relationship is not supported: {relationship.relationship_id}")
        if not relationship.relationship_type.strip():
            raise ValueError(f"empty relationship type: {relationship.relationship_id}")
    if not dataset.domains:
        domain_ids = sorted(
            {
                interaction.domain_id
                for interaction in dataset.interactions
                if interaction.domain_id and interaction.domain_id != "unknown"
            }
            | {
                item.domain_id
                for item in dataset.items
                if item.domain_id and item.domain_id != "unknown"
            }
        )
        dataset.domains = [Domain(domain_id=value, label=value) for value in domain_ids]
    return dataset


def canonical_to_frames(
    dataset: CanonicalDataset,
) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    """Expose canonical records in the legacy graph table shape."""

    ratings = pd.DataFrame(
        [
            {
                "event_id": interaction.event_id,
                "user_id": interaction.user_id,
                "item_id": interaction.item_id,
                "domain_id": interaction.domain_id,
                "rating": interaction.rating,
                "helpfulness": interaction.helpfulness,
                "timestamp": interaction.timestamp,
            }
            for interaction in dataset.interactions
        ],
        columns=[
            "event_id",
            "user_id",
            "item_id",
            "domain_id",
            "rating",
            "helpfulness",
            "timestamp",
        ],
    )
    social = pd.DataFrame(
        [
            {
                "relationship_id": relationship.relationship_id,
                "source_user_id": relationship.source_user_id,
                "target_user_id": relationship.target_user_id,
                "relation_type": relationship.relationship_type,
                "time_bucket": relationship.metadata.get("time_bucket"),
            }
            for relationship in dataset.relationships
        ],
        columns=[
            "relationship_id",
            "source_user_id",
            "target_user_id",
            "relation_type",
            "time_bucket",
        ],
    )
    domains = pd.DataFrame(
        [{"domain_id": domain.domain_id, "label": domain.label} for domain in dataset.domains],
        columns=["domain_id", "label"],
    )
    return ratings, social, domains


def canonical_fingerprint(dataset: CanonicalDataset) -> str:
    """Hash canonical records while excluding machine-local source paths."""

    payload = {
        key: getattr(dataset, key)
        for key in (
            "dataset_id",
            "dataset_version",
            "users",
            "items",
            "interactions",
            "relationships",
            "domains",
        )
    }
    encoded = json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
        default=lambda value: value.model_dump(mode="json"),
    ).encode()
    return hashlib.sha256(encoded).hexdigest()


def dataset_statistics(dataset: CanonicalDataset) -> dict[str, Any]:
    """Return comparable health counts for any adapter."""

    timestamps = [
        interaction.timestamp
        for interaction in dataset.interactions
        if interaction.timestamp is not None
    ]
    return {
        "dataset": dataset.dataset_id,
        "dataset_version": dataset.dataset_version,
        "users": len(dataset.users),
        "items": len(dataset.items),
        "interactions": len(dataset.interactions),
        "relationships": len(dataset.relationships),
        "domains": len(dataset.domains),
        "interaction_types": dict(
            sorted(Counter(item.interaction_type for item in dataset.interactions).items())
        ),
        "relationship_types": dict(
            sorted(Counter(item.relationship_type for item in dataset.relationships).items())
        ),
        "item_types": dict(sorted(Counter(item.item_type for item in dataset.items).items())),
        "timestamp_coverage": len(timestamps) / len(dataset.interactions)
        if dataset.interactions
        else 0.0,
        "review_text_coverage": sum(
            bool(item.review_text) for item in dataset.interactions
        )
        / len(dataset.interactions)
        if dataset.interactions
        else 0.0,
        "timestamp_min": min(timestamps) if timestamps else None,
        "timestamp_max": max(timestamps) if timestamps else None,
    }
