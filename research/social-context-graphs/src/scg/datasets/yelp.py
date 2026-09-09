"""Adapter for the licensed Yelp Open Dataset JSONL export."""

from __future__ import annotations

import json
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from scg.datasets.base import validate_canonical_dataset
from scg.schema import CanonicalDataset, Domain, Interaction, Item, Relationship, User


def _jsonl(path: Path, limit: int | None = None) -> Iterator[dict[str, Any]]:
    if not path.exists():
        raise FileNotFoundError(
            f"Missing Yelp file: {path}. Download the Yelp Open Dataset under its terms "
            "and place the JSONL files in the configured directory."
        )
    with path.open(encoding="utf-8") as handle:
        for index, line in enumerate(handle):
            if limit is not None and index >= limit:
                break
            if line.strip():
                value = json.loads(line)
                if not isinstance(value, dict):
                    raise ValueError(f"Yelp record is not an object: {path}:{index + 1}")
                yield value


def _categories(value: Any) -> list[str]:
    if isinstance(value, list):
        values = value
    elif isinstance(value, str):
        values = value.split(",")
    else:
        values = []
    return [str(item).strip().lower().replace(" ", "_") for item in values if str(item).strip()]


def _timestamp(value: Any) -> int | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        parsed = parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed.astimezone(UTC)
        return int(parsed.timestamp())
    except ValueError:
        return None


def _friends(value: Any) -> list[str]:
    if isinstance(value, list):
        return [str(item).strip() for item in value if str(item).strip()]
    if not value or str(value).strip().lower() == "none":
        return []
    return [item.strip() for item in str(value).split(",") if item.strip()]


@dataclass(frozen=True)
class YelpAdapter:
    root: Path
    config: dict[str, Any]
    dataset_id: str = "yelp"

    def _settings(self) -> dict[str, Any]:
        return self.config.get("datasets", {}).get("yelp", {})

    def load(self) -> CanonicalDataset:
        settings = self._settings()
        users_path = self.root / str(settings.get("users_file", "yelp_academic_dataset_user.json"))
        items_path = self.root / str(
            settings.get("items_file", "yelp_academic_dataset_business.json")
        )
        reviews_path = self.root / str(
            settings.get("interactions_file", "yelp_academic_dataset_review.json")
        )
        limit = settings.get("max_records")
        limit = int(limit) if limit is not None else None

        users: dict[str, User] = {}
        relationships: dict[tuple[str, str], Relationship] = {}
        for record in _jsonl(users_path, limit):
            user_id = str(record["user_id"])
            users[user_id] = User(
                user_id=user_id,
                profile_text=str(record.get("name", "")) or None,
                metadata={
                    key: record[key]
                    for key in (
                        "name",
                        "review_count",
                        "yelping_since",
                        "useful",
                        "funny",
                        "cool",
                        "fans",
                        "average_stars",
                        "elite",
                    )
                    if key in record
                },
            )
            for friend_id in _friends(record.get("friends")):
                users.setdefault(friend_id, User(user_id=friend_id))
                pair = tuple(sorted((user_id, friend_id)))
                if pair[0] == pair[1] or pair in relationships:
                    continue
                relationships[pair] = Relationship(
                    relationship_id=f"relationship_yelp_friend_{len(relationships) + 1:08d}",
                    source_user_id=pair[0],
                    target_user_id=pair[1],
                    relationship_type="friend",
                    directed=False,
                    metadata={"source": "yelp_user_friends"},
                )

        items: dict[str, Item] = {}
        for record in _jsonl(items_path, limit):
            item_id = str(record["business_id"])
            categories = _categories(record.get("categories"))
            items[item_id] = Item(
                item_id=item_id,
                domain_id=categories[0] if categories else "unknown",
                item_type="business",
                categories=categories,
                metadata={
                    key: record[key]
                    for key in (
                        "name",
                        "city",
                        "state",
                        "postal_code",
                        "latitude",
                        "longitude",
                        "stars",
                        "review_count",
                        "is_open",
                        "attributes",
                    )
                    if key in record
                },
            )

        interactions: list[Interaction] = []
        for index, record in enumerate(_jsonl(reviews_path, limit), start=1):
            user_id = str(record["user_id"])
            item_id = str(record["business_id"])
            users.setdefault(user_id, User(user_id=user_id))
            items.setdefault(item_id, Item(item_id=item_id, item_type="business"))
            item = items[item_id]
            interactions.append(
                Interaction(
                    event_id=f"event_yelp_{index:08d}",
                    user_id=user_id,
                    item_id=item_id,
                    rating=float(record["stars"]),
                    domain_id=item.domain_id,
                    timestamp=_timestamp(record.get("date")),
                    interaction_type="review",
                    review_text=str(record.get("text", "")) or None,
                    helpfulness=float(record.get("useful", 0.0)),
                    metadata={
                        key: record[key]
                        for key in ("funny", "cool")
                        if key in record
                    },
                )
            )

        known_users = set(users)
        for relationship in relationships.values():
            known_users.update((relationship.source_user_id, relationship.target_user_id))
        domains = sorted(
            {
                category
                for item in items.values()
                for category in item.categories
            }
            | {
                interaction.domain_id
                for interaction in interactions
                if interaction.domain_id != "unknown"
            }
        )
        result = CanonicalDataset(
            dataset_id=self.dataset_id,
            dataset_version=str(settings.get("version", "yelp-open-dataset")),
            users=[users[user_id] for user_id in sorted(known_users)],
            items=[items[item_id] for item_id in sorted(items)],
            interactions=interactions,
            relationships=list(relationships.values()),
            domains=[Domain(domain_id=domain, label=domain) for domain in domains],
            metadata={"source_root": str(self.root), "licensed_source": True},
        )
        return validate_canonical_dataset(result)
