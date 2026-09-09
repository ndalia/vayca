"""Tolerant adapter for common Douban movie/book/music exports."""

from __future__ import annotations

import csv
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from scg.datasets.base import validate_canonical_dataset
from scg.schema import CanonicalDataset, Domain, Interaction, Item, Relationship, User


def _normalize(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", value.lower()).strip("_")


def _rows(path: Path) -> list[list[str]]:
    if not path.exists():
        raise FileNotFoundError(f"Missing Douban file: {path}")
    result: list[list[str]] = []
    with path.open(encoding="utf-8", errors="replace", newline="") as handle:
        for line in handle:
            value = line.strip()
            if not value or value.startswith("#"):
                continue
            if "::" in value:
                fields = value.split("::")
            elif "," in value:
                fields = next(csv.reader([value]))
            elif "\t" in value:
                fields = value.split("\t")
            else:
                fields = re.split(r"\s+", value)
            result.append([field.strip().strip('"') for field in fields])
    return result


def _header(row: list[str]) -> dict[str, int] | None:
    normalized = [_normalize(value) for value in row]
    known = {
        "user",
        "user_id",
        "item",
        "item_id",
        "rating",
        "value",
        "score",
        "timestamp",
        "date",
        "domain",
        "domain_id",
        "item_type",
        "title",
        "name",
        "text",
        "review",
        "source_user_id",
        "target_user_id",
        "relation_type",
    }
    if not any(value in known for value in normalized):
        return None
    return {value: index for index, value in enumerate(normalized)}


def _field(
    row: list[str], header: dict[str, int] | None, names: tuple[str, ...], fallback: int
) -> str:
    if header is not None:
        for name in names:
            index = header.get(name)
            if index is not None and index < len(row):
                return row[index]
    return row[fallback] if fallback < len(row) else ""


def _time(value: str) -> int | None:
    if not value:
        return None
    try:
        if value.isdigit() or (value.startswith("-") and value[1:].isdigit()):
            return int(value)
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        parsed = parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed.astimezone(UTC)
        return int(parsed.timestamp())
    except ValueError:
        return None


def _type_from_path(path: Path) -> str:
    stem = path.stem.lower()
    for value in ("movie", "book", "music"):
        if value in stem:
            return {"movie": "movies", "book": "books", "music": "music"}[value]
    return "unknown"


def _paths(root: Path, configured: Any, defaults: tuple[str, ...]) -> list[Path]:
    if configured:
        values = configured if isinstance(configured, list) else [configured]
        return [root / str(value) for value in values]
    return [root / value for value in defaults if (root / value).exists()]


@dataclass(frozen=True)
class DoubanAdapter:
    root: Path
    config: dict[str, Any]
    dataset_id: str = "douban"

    def _settings(self) -> dict[str, Any]:
        return self.config.get("datasets", {}).get("douban", {})

    def load(self) -> CanonicalDataset:
        settings = self._settings()
        interaction_paths = _paths(
            self.root,
            settings.get("interactions_files"),
            (
                "ratings.csv",
                "ratings.dat",
                "user_movie.dat",
                "user_book.dat",
                "user_music.dat",
            ),
        )
        if not interaction_paths:
            raise FileNotFoundError(
                f"No Douban interaction files found in {self.root}; configure "
                "datasets.douban.interactions_files."
            )
        users: dict[str, User] = {}
        items: dict[str, Item] = {}
        interactions: list[Interaction] = []
        for path in interaction_paths:
            rows = _rows(path)
            header = _header(rows[0]) if rows else None
            data = rows[1:] if header is not None else rows
            fallback_domain = _type_from_path(path)
            for index, row in enumerate(data, start=1):
                user_id = _field(row, header, ("user_id", "user"), 0)
                item_id = _field(row, header, ("item_id", "item"), 1)
                rating_value = _field(row, header, ("rating", "value", "score"), 2)
                if not user_id or not item_id or not rating_value:
                    continue
                item_type = _field(row, header, ("item_type", "domain_id", "domain"), 4)
                item_type = item_type or fallback_domain
                domain_id = item_type.lower().replace(" ", "_") or "unknown"
                items.setdefault(
                    item_id,
                    Item(
                        item_id=item_id,
                        domain_id=domain_id,
                        item_type=domain_id,
                        categories=[domain_id],
                    ),
                )
                users.setdefault(user_id, User(user_id=user_id))
                interactions.append(
                    Interaction(
                        event_id=f"event_douban_{len(interactions) + 1:08d}",
                        user_id=user_id,
                        item_id=item_id,
                        rating=float(rating_value),
                        domain_id=items[item_id].domain_id,
                        timestamp=_time(_field(row, header, ("timestamp", "date"), 3)),
                        interaction_type="rating",
                        review_text=_field(
                            row, header, ("review_text", "review", "text"), 5
                        )
                        or None,
                    )
                )

        item_paths = _paths(
            self.root,
            settings.get("items_files"),
            ("items.csv", "movies.csv", "books.csv", "music.csv"),
        )
        for path in item_paths:
            rows = _rows(path)
            header = _header(rows[0]) if rows else None
            data = rows[1:] if header is not None else rows
            fallback_domain = _type_from_path(path)
            for row in data:
                item_id = _field(row, header, ("item_id", "item"), 0)
                if not item_id:
                    continue
                item = items.get(item_id)
                domain_id = (
                    item.domain_id if item else fallback_domain
                ) or "unknown"
                metadata = {
                    key: _field(row, header, names, index)
                    for key, names, index in (
                        ("title", ("title", "name"), 1),
                        ("categories", ("categories", "genres", "genre"), 2),
                    )
                    if _field(row, header, names, index)
                }
                categories = [
                    value.strip().lower().replace(" ", "_")
                    for value in re.split(r"[,|/]", str(metadata.get("categories", "")))
                    if value.strip()
                ]
                items[item_id] = Item(
                    item_id=item_id,
                    domain_id=domain_id,
                    item_type=item.item_type if item else domain_id,
                    categories=categories or ([domain_id] if domain_id != "unknown" else []),
                    metadata=metadata,
                )

        relationship_paths = _paths(
            self.root,
            settings.get("relationships_file"),
            (
                "user_friend.dat",
                "user_friends.dat",
                "friends.dat",
                "social.csv",
                "user_friends.csv",
            ),
        )
        relationships: list[Relationship] = []
        directed = bool(settings.get("relationships_directed", True))
        for path in relationship_paths[:1]:
            rows = _rows(path)
            header = _header(rows[0]) if rows else None
            data = rows[1:] if header is not None else rows
            for index, row in enumerate(data, start=1):
                source = _field(row, header, ("source_user_id", "user_id", "user"), 0)
                target = _field(row, header, ("target_user_id", "friend_id", "friend"), 1)
                if not source or not target or source == target:
                    continue
                users.setdefault(source, User(user_id=source))
                users.setdefault(target, User(user_id=target))
                relationships.append(
                    Relationship(
                        relationship_id=f"relationship_douban_{index:08d}",
                        source_user_id=source,
                        target_user_id=target,
                        relationship_type=(
                            _field(row, header, ("relation_type", "relationship_type"), 2)
                            or "friend"
                        ),
                        directed=directed,
                        metadata={"source_file": path.name},
                    )
                )

        domains = sorted(
            {
                item.domain_id
                for item in items.values()
                if item.domain_id != "unknown"
            }
            | {
                interaction.domain_id
                for interaction in interactions
                if interaction.domain_id != "unknown"
            }
        )
        result = CanonicalDataset(
            dataset_id=self.dataset_id,
            dataset_version=str(settings.get("version", "local")),
            users=[users[user_id] for user_id in sorted(users)],
            items=[items[item_id] for item_id in sorted(items)],
            interactions=interactions,
            relationships=relationships,
            domains=[Domain(domain_id=domain, label=domain) for domain in domains],
            metadata={"source_root": str(self.root)},
        )
        return validate_canonical_dataset(result)
