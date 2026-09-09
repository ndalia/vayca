"""Dataset normalization and deterministic fingerprints."""

import hashlib
from pathlib import Path
from typing import Any

import pandas as pd

from scg.config import setting
from scg.data.domains import attach_domains, domain_table
from scg.data.epinions import EpinionsDataset, SocialDataset


def normalize_dataset(
    dataset: SocialDataset,
    config: dict[str, Any],
) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    """Return canonical ratings, observed social edges, and domain rows."""

    ratings = attach_domains(
        dataset.load_interactions(),
        dataset.load_domains(),
        setting(config, "dataset", "domain_mapping", default={}),
        setting(config, "dataset", "default_domain", default="unknown"),
    )
    ratings = ratings[
        ["user_id", "item_id", "domain_id", "rating", "helpfulness", "timestamp"]
    ].copy()
    ratings = ratings.sort_values(
        ["user_id", "domain_id", "item_id", "timestamp"], na_position="last", kind="mergesort"
    ).reset_index(drop=True)
    ratings["event_id"] = [f"event_{index:06d}" for index in range(1, len(ratings) + 1)]
    ratings = ratings[
        ["event_id", "user_id", "item_id", "domain_id", "rating", "helpfulness", "timestamp"]
    ]

    social = dataset.load_relationships().copy()
    social = social[["source_user_id", "target_user_id", "relation_type", "time_bucket"]].astype(
        {"source_user_id": str, "target_user_id": str, "relation_type": str}
    )
    social = social.sort_values(
        ["source_user_id", "target_user_id", "relation_type", "time_bucket"],
        na_position="last",
        kind="mergesort",
    ).reset_index(drop=True)
    social["relationship_id"] = [f"relationship_{index:06d}" for index in range(1, len(social) + 1)]
    social = social[
        ["relationship_id", "source_user_id", "target_user_id", "relation_type", "time_bucket"]
    ]
    return ratings, social, domain_table(ratings)


def load_and_normalize(
    input_dir: Path, config: dict[str, Any]
) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    return normalize_dataset(EpinionsDataset(input_dir, config), config)


def dataset_fingerprint(*frames: pd.DataFrame) -> str:
    digest = hashlib.sha256()
    for frame in frames:
        normalized = (
            frame.fillna("")
            .astype(str)
            .sort_index(axis=1)
            .sort_values(list(frame.columns), kind="mergesort")
        )
        digest.update(normalized.to_csv(index=False).encode("utf-8"))
    return digest.hexdigest()
