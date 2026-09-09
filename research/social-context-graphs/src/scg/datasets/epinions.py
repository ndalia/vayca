"""Canonical adapter for local Epinions exports."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pandas as pd

from scg.data.domains import attach_domains, domain_table
from scg.data.epinions import EpinionsDataset
from scg.datasets.base import validate_canonical_dataset
from scg.schema import CanonicalDataset, Interaction, Item, Relationship, User


@dataclass(frozen=True)
class EpinionsAdapter:
    root: Path
    config: dict[str, Any]
    dataset_id: str = "epinions"

    def load(self) -> CanonicalDataset:
        dataset_config = dict(self.config.get("dataset", {}))
        dataset_config.update(self.config.get("datasets", {}).get("epinions", {}))
        loader = EpinionsDataset(self.root, {"dataset": dataset_config})
        raw_interactions = loader.load_interactions()
        raw_domains = loader.load_domains()
        interactions = attach_domains(
            raw_interactions,
            raw_domains,
            dataset_config.get("domain_mapping", {}),
            dataset_config.get("default_domain", "unknown"),
        ).sort_values(
            ["user_id", "domain_id", "item_id", "timestamp"],
            na_position="last",
            kind="mergesort",
        )
        relationships = loader.load_relationships()
        user_ids = sorted(
            set(interactions["user_id"].astype(str))
            | set(relationships["source_user_id"].astype(str))
            | set(relationships["target_user_id"].astype(str))
        )
        item_rows = interactions.groupby("item_id", sort=True).agg(
            domain_id=("domain_id", "first")
        )
        items = [
            Item(
                item_id=str(item_id),
                domain_id=str(row.domain_id),
                item_type="rating_item",
                categories=[str(row.domain_id)],
            )
            for item_id, row in item_rows.iterrows()
        ]
        canonical_interactions = [
            Interaction(
                event_id=f"event_epinions_{index:08d}",
                user_id=str(row.user_id),
                item_id=str(row.item_id),
                rating=float(row.rating),
                domain_id=str(row.domain_id),
                helpfulness=(
                    None
                    if row.helpfulness is None or pd.isna(row.helpfulness)
                    else float(row.helpfulness)
                ),
                timestamp=(
                    None
                    if row.timestamp is None or pd.isna(row.timestamp)
                    else int(row.timestamp)
                ),
                interaction_type="rating",
            )
            for index, row in enumerate(interactions.itertuples(index=False), start=1)
        ]
        canonical_relationships = [
            Relationship(
                relationship_id=f"relationship_epinions_{index:08d}",
                source_user_id=str(row.source_user_id),
                target_user_id=str(row.target_user_id),
                relationship_type=str(row.relation_type),
                directed=True,
                metadata={"time_bucket": row.time_bucket},
            )
            for index, row in enumerate(relationships.itertuples(index=False), start=1)
            if str(row.source_user_id) != str(row.target_user_id)
        ]
        result = CanonicalDataset(
            dataset_id=self.dataset_id,
            dataset_version=str(
                self.config.get("datasets", {}).get("epinions", {}).get("version", "local")
            ),
            users=[User(user_id=user_id) for user_id in user_ids],
            items=items,
            interactions=canonical_interactions,
            relationships=canonical_relationships,
            domains=[
                {"domain_id": str(row.domain_id), "label": str(row.label)}
                for row in domain_table(interactions).itertuples(index=False)
            ],
            metadata={"source_root": str(self.root)},
        )
        return validate_canonical_dataset(result)
