"""Tolerant local-file adapter for common Epinions text exports.

The adapter intentionally does not download data. Epinions releases found in
the wild differ in delimiter and optional-column layout, so the parser accepts
headered CSV/TSV/whitespace files and the common positional forms.
"""

import csv
import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Protocol

import pandas as pd


class SocialDataset(Protocol):
    def load_interactions(self) -> pd.DataFrame: ...

    def load_relationships(self) -> pd.DataFrame: ...

    def load_domains(self) -> pd.DataFrame: ...


def _read_rows(path: Path) -> list[list[str]]:
    if not path.exists():
        raise FileNotFoundError(
            f"Missing dataset file: {path}. Place the public Epinions files there; "
            "no download is automatic."
        )
    rows: list[list[str]] = []
    with path.open(encoding="utf-8", errors="replace", newline="") as handle:
        for raw_line in handle:
            line = raw_line.strip()
            if not line or line.startswith("#"):
                continue
            if "," in line:
                values = next(csv.reader([line]))
            else:
                values = re.split(r"[\t; ]+", line)
            rows.append([value.strip().strip('"') for value in values])
    if not rows:
        raise ValueError(f"Dataset file is empty: {path}")
    return rows


def _normalize_header(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", value.lower()).strip("_")


def _header_indices(row: list[str]) -> dict[str, int] | None:
    normalized = [_normalize_header(value) for value in row]
    known = {
        "user",
        "user_id",
        "source_user_id",
        "target_user_id",
        "item",
        "item_id",
        "rating",
        "timestamp",
        "helpfulness",
        "domain",
        "domain_id",
        "relation_type",
        "time_bucket",
        "category",
    }
    if not any(value in known for value in normalized):
        return None
    return {value: index for index, value in enumerate(normalized)}


def _index(indices: dict[str, int] | None, *names: str) -> int | None:
    if indices is None:
        return None
    for name in names:
        if name in indices:
            return indices[name]
    return None


def _field(
    row: list[str], indices: dict[str, int] | None, names: tuple[str, ...], fallback: int
) -> str:
    index = _index(indices, *names)
    return (
        row[index]
        if index is not None and index < len(row)
        else (row[fallback] if fallback < len(row) else "")
    )


def _optional_float(value: str) -> float | None:
    return None if not value else float(value)


def _optional_int(value: str) -> int | None:
    if not value:
        return None
    return int(float(value))


def _identifier(value: str) -> str:
    text = str(value).strip()
    if "e" not in text.lower():
        return text
    try:
        number = Decimal(text)
    except InvalidOperation:
        return text
    return str(number.to_integral_value()) if number == number.to_integral_value() else text


@dataclass(frozen=True)
class EpinionsDataset:
    """Load local Epinions-style files without coupling downstream code to them."""

    root: Path
    config: dict[str, Any]

    def _path(self, key: str) -> Path:
        name = self.config.get("dataset", {}).get(key)
        if not name:
            raise ValueError(f"Missing dataset.{key} in data configuration")
        return self.root / str(name)

    def load_interactions(self) -> pd.DataFrame:
        rows = _read_rows(self._path("ratings_file"))
        indices = _header_indices(rows[0])
        data = rows[1:] if indices is not None else rows
        fourth_column = self.config.get("dataset", {}).get("fourth_column", "timestamp")
        records: list[dict[str, Any]] = []
        for row in data:
            user_id = _field(row, indices, ("user_id", "user"), 0)
            item_id = _field(row, indices, ("item_id", "item"), 1)
            rating = _field(row, indices, ("rating",), 2)
            if indices is not None:
                helpfulness = _field(row, indices, ("helpfulness",), 3)
                timestamp = _field(row, indices, ("timestamp",), 4)
                domain_id = _field(row, indices, ("domain_id", "domain", "category"), 5)
            elif len(row) >= 6:
                domain_id, rating, helpfulness, timestamp = row[2:6]
            elif len(row) >= 5:
                helpfulness, timestamp = row[3], row[4]
                domain_id = ""
            elif len(row) >= 4 and fourth_column == "helpfulness":
                helpfulness, timestamp = row[3], ""
                domain_id = ""
            else:
                helpfulness, timestamp, domain_id = "", row[3] if len(row) >= 4 else "", ""
            records.append(
                {
                    "user_id": _identifier(user_id),
                    "item_id": _identifier(item_id),
                    "domain_id": _identifier(domain_id),
                    "rating": float(rating),
                    "helpfulness": _optional_float(helpfulness),
                    "timestamp": _optional_int(timestamp),
                }
            )
        return pd.DataFrame(records)

    def load_relationships(self) -> pd.DataFrame:
        rows = _read_rows(self._path("relationships_file"))
        indices = _header_indices(rows[0])
        data = rows[1:] if indices is not None else rows
        records: list[dict[str, Any]] = []
        for row in data:
            source = _field(row, indices, ("source_user_id", "user_id", "user"), 0)
            target = _field(row, indices, ("target_user_id",), 1)
            relation = _field(row, indices, ("relation_type",), 2) or "explicit_trust"
            time_bucket = _field(row, indices, ("time_bucket", "timestamp"), 3)
            records.append(
                {
                    "source_user_id": _identifier(source),
                    "target_user_id": _identifier(target),
                    "relation_type": relation
                    if not relation.replace(".", "", 1).isdigit()
                    else "explicit_trust",
                    "time_bucket": time_bucket or None,
                }
            )
        return pd.DataFrame(records)

    def load_domains(self) -> pd.DataFrame:
        configured = self.config.get("dataset", {}).get("domains_file")
        if not configured or not (self.root / str(configured)).exists():
            return pd.DataFrame(columns=["item_id", "domain_id"])
        rows = _read_rows(self.root / str(configured))
        indices = _header_indices(rows[0])
        data = rows[1:] if indices is not None else rows
        return pd.DataFrame(
            [
                {
                    "item_id": _identifier(_field(row, indices, ("item_id", "item"), 0)),
                    "domain_id": _identifier(
                        _field(row, indices, ("domain_id", "domain", "category"), 1)
                    ),
                }
                for row in data
            ]
        )
