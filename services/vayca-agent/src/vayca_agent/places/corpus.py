"""DuckDB-backed access to an FSQ Places Parquet release and deltas.

The corpus is a cold provider dataset.  It never becomes the tenant-scoped
canonical identity: :class:`vayca_agent.places.store.PlaceStore` materializes
selected rows into the private SQL tables.
"""

from __future__ import annotations

import json
import math
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol

try:  # Keep import errors actionable for local tooling before ``uv sync``.
    import duckdb
except ImportError:  # pragma: no cover - exercised only in an uninstalled environment
    duckdb = None  # type: ignore[assignment]


EARTH_RADIUS_METERS = 6_371_008.8


class CorpusError(RuntimeError):
    """Base exception for cold corpus access."""


class CorpusSchemaError(CorpusError, ValueError):
    """Raised when a release does not expose the fields needed for a query."""


class CorpusManifestError(CorpusError, ValueError):
    """Raised when a configured release manifest is incomplete or invalid."""


@dataclass(frozen=True, slots=True)
class CorpusLicense:
    """Operator attestation that a cold release may be used by VAYCA."""

    name: str
    url: str
    attribution: str
    metadata: Mapping[str, Any] = field(default_factory=dict, repr=False, compare=False)

    @classmethod
    def from_mapping(cls, value: Mapping[str, Any] | None) -> CorpusLicense:
        if not isinstance(value, Mapping):
            raise CorpusManifestError("corpus manifest requires license metadata")
        name = _required_text(value, ("name", "id", "license_id"), "license name")
        url = _required_text(
            value, ("url", "license_url", "terms_url", "source_url"), "license URL"
        )
        if not re.match(r"^https?://[^\s]+$", url):
            raise CorpusManifestError("corpus license URL must use HTTP or HTTPS")
        attribution = _required_text(
            value, ("attribution", "required_attribution"), "license attribution"
        )
        return cls(name=name, url=url, attribution=attribution, metadata=dict(value))


@dataclass(frozen=True, slots=True)
class CorpusManifest:
    """Validated, server-controlled configuration for one cold release."""

    release_path: str | tuple[str, ...]
    release_id: str
    provider: str
    delta_paths: tuple[str, ...]
    license: CorpusLicense

    @classmethod
    def from_mapping(cls, value: Mapping[str, Any]) -> CorpusManifest:
        if not isinstance(value, Mapping):
            raise CorpusManifestError("corpus manifest must be a JSON object")
        release_path_value = value.get("release_path")
        release_path: str | tuple[str, ...]
        if isinstance(release_path_value, (str, Path)):
            release_path = str(release_path_value).strip()
            if not release_path:
                raise CorpusManifestError("corpus manifest release_path is required")
        elif isinstance(release_path_value, Sequence) and not isinstance(
            release_path_value, (bytes, bytearray)
        ):
            paths = tuple(str(item).strip() for item in release_path_value if str(item).strip())
            if not paths:
                raise CorpusManifestError("corpus manifest release_path is required")
            release_path = paths
        else:
            raise CorpusManifestError("corpus manifest release_path is required")
        release_id = _required_text(value, ("release_id", "version"), "release_id")
        provider = str(value.get("provider") or "foursquare").strip()
        if not provider:
            raise CorpusManifestError("corpus manifest provider is required")
        delta_paths_value = value.get("delta_paths", ())
        delta_paths: tuple[str, ...]
        if isinstance(delta_paths_value, (str, Path)):
            delta_paths = (str(delta_paths_value),)
        elif isinstance(delta_paths_value, Sequence):
            delta_paths = tuple(
                str(item).strip() for item in delta_paths_value if str(item).strip()
            )
        else:
            raise CorpusManifestError("corpus manifest delta_paths must be a list")
        license_value = value.get("license") or value.get("license_metadata")
        return cls(
            release_path=release_path,
            release_id=release_id,
            provider=provider,
            delta_paths=delta_paths,
            license=CorpusLicense.from_mapping(license_value),
        )

    def corpus(self) -> FSQParquetCorpus:
        return FSQParquetCorpus(
            self.release_path,
            release_id=self.release_id,
            provider=self.provider,
            delta_paths=self.delta_paths,
            license_metadata=self.license.metadata,
        )


def load_manifest(path: str | Path) -> CorpusManifest:
    """Read and validate a server-controlled JSON release manifest."""

    try:
        value = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise CorpusManifestError("could not read corpus manifest") from exc
    return CorpusManifest.from_mapping(value)


def load_corpus_manifest(path: str | Path) -> FSQParquetCorpus:
    """Read a validated manifest and construct its licensed cold corpus."""

    return load_manifest(path).corpus()


@dataclass(frozen=True, slots=True)
class CorpusPlace:
    """Provider row normalized to the small identity materialization contract."""

    # ``fsq_place_id`` remains as a compatibility field for FSQ callers.  A
    # generic corpus can use ``external_id`` and ``provider`` instead.
    fsq_place_id: str = ""
    name: str = ""
    latitude: float | None = None
    longitude: float | None = None
    address: str | None = None
    locality: str | None = None
    region: str | None = None
    country: str | None = None
    categories: tuple[str, ...] = ()
    website: str | None = None
    phone: str | None = None
    date_closed: str | None = None
    release_id: str | None = None
    active: bool = True
    external_id: str | None = None
    provider: str = "foursquare"
    license_metadata: Mapping[str, Any] = field(default_factory=dict, repr=False, compare=False)
    raw: Mapping[str, Any] = field(default_factory=dict, repr=False, compare=False)

    def __post_init__(self) -> None:
        identifier = (self.external_id or self.fsq_place_id).strip()
        if not identifier:
            raise ValueError("corpus place external_id is required")
        if not self.external_id:
            object.__setattr__(self, "external_id", identifier)
        if not self.fsq_place_id:
            object.__setattr__(self, "fsq_place_id", identifier)
        if not self.provider.strip():
            object.__setattr__(self, "provider", "foursquare")


@dataclass(frozen=True, slots=True)
class CorpusDelta:
    """One FSQ add/update/remove/merge operation and its redirect target."""

    fsq_place_id: str
    action: str
    place: CorpusPlace | None = None
    redirect_to: str | None = None
    release_id: str | None = None
    observed_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    provider: str = "foursquare"
    raw: Mapping[str, Any] = field(default_factory=dict, repr=False, compare=False)

    @property
    def external_id(self) -> str:
        """Provider-neutral alias for the legacy FSQ field."""

        return self.fsq_place_id


class PlaceCorpus(Protocol):
    """Minimal cold-corpus interface consumed by materialization workers."""

    def query_bbox(
        self,
        min_latitude: float,
        min_longitude: float,
        max_latitude: float,
        max_longitude: float,
        *,
        category: str | None = None,
        limit: int = 100,
    ) -> list[CorpusPlace]: ...

    def query_radius(
        self,
        latitude: float,
        longitude: float,
        radius_meters: float,
        *,
        category: str | None = None,
        limit: int = 100,
    ) -> list[CorpusPlace]: ...

    def get_place(self, external_id: str) -> CorpusPlace | None: ...


def ingest_release(
    release_path: str | Path | Sequence[str | Path],
    *,
    release_id: str | None = None,
    provider: str = "foursquare",
    delta_paths: Sequence[str | Path] = (),
    license_metadata: Mapping[str, Any] | None = None,
) -> FSQParquetCorpus:
    """Create a licensed cold corpus reader and optionally apply delta files."""

    if license_metadata is None:
        raise CorpusManifestError("corpus ingestion requires license metadata")

    return FSQParquetCorpus(
        release_path,
        release_id=release_id,
        provider=provider,
        delta_paths=delta_paths,
        license_metadata=license_metadata,
    )


class FSQParquetCorpus:
    """Read an FSQ Places Parquet release with deterministic local spatial filters.

    DuckDB performs the Parquet scan and the coarse bounding-box predicate;
    radius and corridor checks use the same normalized coordinates with a
    small, dependency-free geodesic calculation.  Hot tenant queries belong
    to ``PlaceStore`` and require PostGIS.
    """

    def __init__(
        self,
        release_path: str | Path | Sequence[str | Path],
        *,
        release_id: str | None = None,
        provider: str = "foursquare",
        delta_paths: Sequence[str | Path] = (),
        license_metadata: Mapping[str, Any] | None = None,
    ) -> None:
        self.release_id = release_id
        self.provider = provider.strip() or "foursquare"
        self._license_metadata = (
            dict(CorpusLicense.from_mapping(license_metadata).metadata)
            if license_metadata is not None
            else {}
        )
        self._release_paths = _paths(release_path)
        if not self._release_paths:
            raise ValueError("at least one FSQ Parquet release path is required")
        self._delta_sequence: list[CorpusDelta] = []
        self._history_sequence: list[CorpusDelta] = []
        self._latest_delta: dict[str, CorpusDelta] = {}
        for path in delta_paths:
            self.apply_delta(path)

    @property
    def release_paths(self) -> tuple[str, ...]:
        return self._release_paths

    @property
    def license_metadata(self) -> Mapping[str, Any]:
        """Return the validated operator license attestation."""

        return dict(self._license_metadata)

    @property
    def license_verified(self) -> bool:
        return bool(self._license_metadata)

    def ingest_release(
        self,
        release_path: str | Path | Sequence[str | Path],
        *,
        release_id: str | None = None,
        license_metadata: Mapping[str, Any] | None = None,
    ) -> FSQParquetCorpus:
        """Switch the current release, preserving deltas as history."""

        paths = _paths(release_path)
        if not paths:
            raise ValueError("at least one FSQ Parquet release path is required")
        self._release_paths = paths
        # A full release is authoritative.  Earlier deltas remain available
        # through history, but must not resurrect rows omitted from the new
        # release.
        self._delta_sequence.clear()
        self._latest_delta.clear()
        if release_id is not None:
            self.release_id = release_id
        if license_metadata is not None:
            self._license_metadata = dict(CorpusLicense.from_mapping(license_metadata).metadata)
        return self

    def apply_delta(
        self,
        changes: Mapping[str, Any] | Iterable[Mapping[str, Any]] | str | Path,
    ) -> int:
        """Apply one or more FSQ delta records and return the applied count."""

        if isinstance(changes, (str, Path)):
            records = _delta_records_from_path(str(changes))
        elif isinstance(changes, Mapping):
            records = [changes]
        else:
            records = list(changes)
        for record in records:
            delta = _parse_delta(
                record, release_id=self.release_id, license_metadata=self._license_metadata
            )
            self._delta_sequence.append(delta)
            self._history_sequence.append(delta)
            self._latest_delta[_delta_key(delta.provider, delta.fsq_place_id)] = delta
        return len(records)

    def history(
        self,
        fsq_place_id: str,
        *,
        provider: str | None = None,
    ) -> tuple[CorpusDelta, ...]:
        """Return immutable delta history for one provider ID."""

        identifier = str(fsq_place_id).strip()
        expected_provider = provider or self.provider
        return tuple(
            item
            for item in self._history_sequence
            if item.fsq_place_id == identifier and item.provider == expected_provider
        )

    def redirect_for(self, fsq_place_id: str, *, provider: str | None = None) -> str | None:
        """Return the latest merge redirect for an FSQ ID, if one exists."""

        delta = self._latest_delta.get(
            _delta_key(provider or self.provider, str(fsq_place_id).strip())
        )
        return delta.redirect_to if delta and delta.action in {"merge", "redirect"} else None

    def get_place(
        self,
        fsq_place_id: str,
        *,
        provider: str | None = None,
    ) -> CorpusPlace | None:
        """Read one active row after applying all deltas."""

        identifier = str(fsq_place_id).strip()
        if not identifier:
            return None
        expected_provider = provider or self.provider
        rows: dict[str, CorpusPlace] = {}
        for path in self._release_paths:
            for row in self._read_rows(path, fsq_id=identifier):
                place = _place_from_mapping(
                    row,
                    release_id=self.release_id,
                    provider=expected_provider,
                    license_metadata=self._license_metadata,
                )
                rows[_place_key(place)] = place
        self._apply_deltas(rows)
        resolved_place = rows.get(_delta_key(expected_provider, identifier))
        return resolved_place if resolved_place and resolved_place.active else None

    def query_bbox(
        self,
        min_latitude: float,
        min_longitude: float,
        max_latitude: float,
        max_longitude: float,
        *,
        category: str | None = None,
        limit: int = 100,
    ) -> list[CorpusPlace]:
        """Return active corpus rows within an inclusive latitude/longitude box."""

        _validate_limit(limit)
        if min_latitude > max_latitude or min_longitude > max_longitude:
            raise ValueError("bbox minimums must not exceed maximums")
        if not -90 <= min_latitude <= 90 or not -90 <= max_latitude <= 90:
            raise ValueError("latitude must be between -90 and 90")
        if not -180 <= min_longitude <= 180 or not -180 <= max_longitude <= 180:
            raise ValueError("longitude must be between -180 and 180")
        rows: dict[str, CorpusPlace] = {}
        bbox = (min_latitude, min_longitude, max_latitude, max_longitude)
        for path in self._release_paths:
            for row in self._read_rows(path, bbox=bbox):
                place = _place_from_mapping(
                    row,
                    release_id=self.release_id,
                    provider=self.provider,
                    license_metadata=self._license_metadata,
                )
                rows[_place_key(place)] = place
        self._apply_deltas(rows)
        result = [
            place
            for place in rows.values()
            if place.active and _in_bbox(place, bbox) and _category_matches(place, category)
        ]
        return _sorted_places(result)[:limit]

    def query_radius(
        self,
        latitude: float,
        longitude: float,
        radius_meters: float,
        *,
        category: str | None = None,
        limit: int = 100,
    ) -> list[CorpusPlace]:
        """Return active rows within a great-circle radius, nearest first."""

        _validate_limit(limit)
        if radius_meters <= 0:
            raise ValueError("radius_meters must be positive")
        _validate_coordinate(latitude, longitude)
        delta_lat = radius_meters / 111_320
        cos_lat = max(0.01, math.cos(math.radians(latitude)))
        delta_lon = radius_meters / (111_320 * cos_lat)
        candidates = self.query_bbox(
            max(-90.0, latitude - delta_lat),
            max(-180.0, longitude - delta_lon),
            min(90.0, latitude + delta_lat),
            min(180.0, longitude + delta_lon),
            category=category,
            limit=5_000,
        )
        ranked = [
            (distance, place)
            for place in candidates
            if (distance := _distance_m(latitude, longitude, place.latitude, place.longitude))
            <= radius_meters
        ]
        ranked.sort(key=lambda item: (item[0], item[1].external_id or item[1].fsq_place_id))
        return [place for _, place in ranked[:limit]]

    def query_corridor(
        self,
        origin_latitude: float,
        origin_longitude: float,
        destination_latitude: float,
        destination_longitude: float,
        max_detour_meters: float,
        *,
        category: str | None = None,
        limit: int = 100,
    ) -> list[CorpusPlace]:
        """Return rows within a detour corridor around a straight route segment."""

        _validate_limit(limit)
        if max_detour_meters <= 0:
            raise ValueError("max_detour_meters must be positive")
        _validate_coordinate(origin_latitude, origin_longitude)
        _validate_coordinate(destination_latitude, destination_longitude)
        lat_pad = max_detour_meters / 111_320
        mid_lat = (origin_latitude + destination_latitude) / 2
        lon_pad = max_detour_meters / (111_320 * max(0.01, math.cos(math.radians(mid_lat))))
        candidates = self.query_bbox(
            max(-90.0, min(origin_latitude, destination_latitude) - lat_pad),
            max(-180.0, min(origin_longitude, destination_longitude) - lon_pad),
            min(90.0, max(origin_latitude, destination_latitude) + lat_pad),
            min(180.0, max(origin_longitude, destination_longitude) + lon_pad),
            category=category,
            limit=5_000,
        )
        ranked = [
            (distance, place)
            for place in candidates
            if (
                distance := _distance_to_segment_m(
                    place.latitude,
                    place.longitude,
                    origin_latitude,
                    origin_longitude,
                    destination_latitude,
                    destination_longitude,
                )
            )
            <= max_detour_meters
        ]
        ranked.sort(key=lambda item: (item[0], item[1].external_id or item[1].fsq_place_id))
        return [place for _, place in ranked[:limit]]

    def _apply_deltas(self, rows: dict[str, CorpusPlace]) -> None:
        for delta in self._delta_sequence:
            identifier = _delta_key(delta.provider, delta.fsq_place_id)
            if delta.action in {"remove", "delete", "merge", "redirect"}:
                rows.pop(identifier, None)
                continue
            if delta.place is None:
                continue
            current = rows.get(identifier)
            rows[identifier] = _merge_places(current, delta.place)

    def _read_rows(
        self,
        path: str,
        *,
        bbox: tuple[float, float, float, float] | None = None,
        fsq_id: str | None = None,
    ) -> list[dict[str, Any]]:
        if duckdb is None:  # pragma: no cover - dependency is declared in pyproject
            raise CorpusError("DuckDB is required for FSQ Parquet access; run uv sync")
        try:
            connection = duckdb.connect(database=":memory:")
            try:
                description = connection.execute(
                    "DESCRIBE SELECT * FROM read_parquet(?)", [path]
                ).fetchall()
                columns = [str(row[0]) for row in description]
                id_column = _column(columns, _ID_COLUMNS)
                if id_column is None:
                    raise CorpusSchemaError(f"FSQ release {path!r} has no fsq place ID column")
                clauses = ["1 = 1"]
                parameters: list[Any] = []
                if bbox is not None:
                    lat_column = _column(columns, _LAT_COLUMNS)
                    lon_column = _column(columns, _LON_COLUMNS)
                    if lat_column is None or lon_column is None:
                        raise CorpusSchemaError(
                            f"FSQ release {path!r} has no latitude/longitude columns"
                        )
                    clauses.extend(
                        [
                            f"TRY_CAST({_quote(lat_column)} AS DOUBLE) BETWEEN ? AND ?",
                            f"TRY_CAST({_quote(lon_column)} AS DOUBLE) BETWEEN ? AND ?",
                        ]
                    )
                    parameters.extend([bbox[0], bbox[2], bbox[1], bbox[3]])
                if fsq_id is not None:
                    clauses.append(f"CAST({_quote(id_column)} AS VARCHAR) = ?")
                    parameters.append(fsq_id)
                query = "SELECT * FROM read_parquet(?) WHERE " + " AND ".join(clauses)
                values = connection.execute(query, [path, *parameters]).fetchall()
                names = [str(item[0]) for item in connection.description]
                return [dict(zip(names, value, strict=True)) for value in values]
            finally:
                connection.close()
        except CorpusSchemaError:
            raise
        except Exception as exc:
            raise CorpusError(f"could not read FSQ Parquet release {path!r}: {exc}") from exc


FSQCorpus = FSQParquetCorpus


_ID_COLUMNS = (
    "fsq_place_id",
    "fsq_id",
    "external_id",
    "provider_place_id",
    "overture_id",
    "place_id",
    "id",
)
_LAT_COLUMNS = ("latitude", "lat")
_LON_COLUMNS = ("longitude", "lon", "lng")
_NAME_COLUMNS = ("name", "fsq_name", "title")
_ADDRESS_COLUMNS = ("address", "formatted_address", "street_address")
_LOCALITY_COLUMNS = ("locality", "city", "town")
_REGION_COLUMNS = ("region", "state", "state_or_province")
_COUNTRY_COLUMNS = ("country", "country_code")
_CATEGORY_COLUMNS = (
    "fsq_category_labels",
    "category_labels",
    "categories",
    "category",
)
_WEBSITE_COLUMNS = ("website", "url")
_PHONE_COLUMNS = ("phone", "tel")
_CLOSED_COLUMNS = ("date_closed", "closed_at", "closed")


def _paths(value: str | Path | Sequence[str | Path]) -> tuple[str, ...]:
    if isinstance(value, (str, Path)):
        return (str(value),)
    return tuple(str(item) for item in value)


def _column(columns: Sequence[str], choices: Sequence[str]) -> str | None:
    lowered = {column.casefold(): column for column in columns}
    for choice in choices:
        if choice in lowered:
            return lowered[choice]
    return None


def _quote(identifier: str) -> str:
    return '"' + identifier.replace('"', '""') + '"'


def _place_from_mapping(
    row: Mapping[str, Any],
    *,
    release_id: str | None = None,
    provider: str = "foursquare",
    allow_missing_id: bool = False,
    license_metadata: Mapping[str, Any] | None = None,
) -> CorpusPlace:
    identifier = _string(_pick(row, _ID_COLUMNS))
    if not identifier and not allow_missing_id:
        raise CorpusSchemaError("FSQ row has no fsq place ID")
    identifier = identifier or "unknown"
    name = _string(_pick(row, _NAME_COLUMNS)) or identifier
    latitude = _float(_pick(row, _LAT_COLUMNS))
    longitude = _float(_pick(row, _LON_COLUMNS))
    categories = _categories(_pick(row, _CATEGORY_COLUMNS))
    closed = _pick(row, _CLOSED_COLUMNS)
    closed_text = _string(closed)
    active = not _is_closed(closed)
    row_provider = _string(row.get("provider") or row.get("source")) or provider
    return CorpusPlace(
        fsq_place_id=identifier,
        name=name,
        latitude=latitude,
        longitude=longitude,
        address=_string(_pick(row, _ADDRESS_COLUMNS)),
        locality=_string(_pick(row, _LOCALITY_COLUMNS)),
        region=_string(_pick(row, _REGION_COLUMNS)),
        country=_string(_pick(row, _COUNTRY_COLUMNS)),
        categories=categories,
        website=_string(_pick(row, _WEBSITE_COLUMNS)),
        phone=_string(_pick(row, _PHONE_COLUMNS)),
        date_closed=closed_text,
        release_id=release_id,
        active=active,
        external_id=identifier,
        provider=row_provider,
        license_metadata=dict(license_metadata or {}),
        raw=dict(row),
    )


def _pick(row: Mapping[str, Any], choices: Sequence[str]) -> Any:
    lowered = {str(key).casefold(): value for key, value in row.items()}
    for choice in choices:
        if choice in lowered:
            return lowered[choice]
    return None


def _parse_delta(
    row: Mapping[str, Any],
    *,
    release_id: str | None,
    license_metadata: Mapping[str, Any] | None = None,
) -> CorpusDelta:
    action = (_string(row.get("action") or row.get("operation") or "update") or "update").casefold()
    nested = row.get("place")
    payload: Mapping[str, Any]
    if isinstance(nested, Mapping):
        payload = nested
    else:
        payload = row
    identifier = _string(
        row.get("fsq_place_id")
        or row.get("fsq_id")
        or row.get("external_id")
        or row.get("provider_place_id")
        or row.get("place_id")
        or _pick(payload, _ID_COLUMNS)
    )
    if not identifier:
        raise CorpusSchemaError("FSQ delta has no fsq place ID")
    redirect = row.get("redirect_to") or row.get("redirect")
    if isinstance(redirect, Mapping):
        redirect = (
            redirect.get("fsq_place_id")
            or redirect.get("fsq_id")
            or redirect.get("place_id")
            or redirect.get("id")
        )
    redirect_to = _string(redirect)
    place = None
    if action not in {"remove", "delete", "merge", "redirect"}:
        place = _place_from_mapping(
            {**dict(payload), "fsq_place_id": identifier},
            release_id=release_id,
            provider=_string(row.get("provider") or row.get("source")) or "foursquare",
            allow_missing_id=True,
            license_metadata=license_metadata,
        )
    observed = row.get("observed_at") or row.get("timestamp") or row.get("updated_at")
    return CorpusDelta(
        fsq_place_id=identifier,
        action=action,
        place=place,
        redirect_to=redirect_to,
        release_id=release_id,
        observed_at=_datetime(observed),
        provider=_string(row.get("provider") or row.get("source")) or "foursquare",
        raw=dict(row),
    )


def _delta_records_from_path(path: str) -> list[Mapping[str, Any]]:
    if path.casefold().endswith((".parquet", ".parq")):
        if duckdb is None:  # pragma: no cover
            raise CorpusError("DuckDB is required for FSQ Parquet delta access; run uv sync")
        connection = duckdb.connect(database=":memory:")
        try:
            description = connection.execute(
                "DESCRIBE SELECT * FROM read_parquet(?)", [path]
            ).fetchall()
            names = [str(item[0]) for item in description]
            values = connection.execute("SELECT * FROM read_parquet(?)", [path]).fetchall()
            return [dict(zip(names, value, strict=True)) for value in values]
        except Exception as exc:
            raise CorpusError(f"could not read FSQ delta {path!r}: {exc}") from exc
        finally:
            connection.close()
    text = Path(path).read_text(encoding="utf-8")
    if not text.strip():
        return []
    parsed = (
        json.loads(text)
        if text.lstrip().startswith("[")
        else [json.loads(line) for line in text.splitlines() if line.strip()]
    )
    if isinstance(parsed, Mapping):
        return [parsed]
    if not isinstance(parsed, list) or any(not isinstance(item, Mapping) for item in parsed):
        raise CorpusSchemaError("FSQ delta file must contain JSON objects")
    return parsed


def _merge_places(current: CorpusPlace | None, patch: CorpusPlace) -> CorpusPlace:
    if current is None:
        return patch
    raw = {**dict(current.raw), **dict(patch.raw)}
    return _place_from_mapping(
        raw,
        release_id=patch.release_id or current.release_id,
        provider=patch.provider or current.provider,
        license_metadata=patch.license_metadata or current.license_metadata,
        allow_missing_id=True,
    )


def _place_key(place: CorpusPlace) -> str:
    return _delta_key(place.provider, place.external_id or place.fsq_place_id)


def _delta_key(provider: str, external_id: str) -> str:
    return f"{provider.casefold().strip()}:{external_id.strip()}"


def _categories(value: Any) -> tuple[str, ...]:
    if value is None:
        return ()
    values: Any = value
    if isinstance(value, str):
        stripped = value.strip()
        if stripped.startswith("["):
            try:
                values = json.loads(stripped)
            except json.JSONDecodeError:
                values = stripped
        else:
            values = stripped.replace("|", ",")
    if isinstance(values, Mapping):
        values = values.get("label") or values.get("name") or values.get("id") or []
    if not isinstance(values, (list, tuple, set)):
        values = [values]
    result: list[str] = []
    for item in values:
        if isinstance(item, Mapping):
            item = item.get("label") or item.get("name") or item.get("id")
        value_text = _string(item)
        if value_text and value_text not in result:
            result.append(value_text)
    return tuple(result[:20])


def _category_matches(place: CorpusPlace, category: str | None) -> bool:
    if not category:
        return True
    expected = category.casefold().strip()
    return any(
        expected == item.casefold() or expected in item.casefold() for item in place.categories
    )


def _in_bbox(place: CorpusPlace, bbox: tuple[float, float, float, float]) -> bool:
    if place.latitude is None or place.longitude is None:
        return False
    return bbox[0] <= place.latitude <= bbox[2] and bbox[1] <= place.longitude <= bbox[3]


def _sorted_places(places: Iterable[CorpusPlace]) -> list[CorpusPlace]:
    return sorted(places, key=lambda item: (item.name.casefold(), item.fsq_place_id))


def _distance_m(lat1: float, lon1: float, lat2: float | None, lon2: float | None) -> float:
    if lat2 is None or lon2 is None:
        return math.inf
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    d_phi = math.radians(lat2 - lat1)
    d_lambda = math.radians(lon2 - lon1)
    value = math.sin(d_phi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(d_lambda / 2) ** 2
    return EARTH_RADIUS_METERS * 2 * math.atan2(math.sqrt(value), math.sqrt(max(0.0, 1 - value)))


def _distance_to_segment_m(
    latitude: float | None,
    longitude: float | None,
    origin_latitude: float,
    origin_longitude: float,
    destination_latitude: float,
    destination_longitude: float,
) -> float:
    if latitude is None or longitude is None:
        return math.inf
    scale_y = 111_320.0
    scale_x = scale_y * max(
        0.01, math.cos(math.radians((origin_latitude + destination_latitude) / 2))
    )
    px = (longitude - origin_longitude) * scale_x
    py = (latitude - origin_latitude) * scale_y
    dx = (destination_longitude - origin_longitude) * scale_x
    dy = (destination_latitude - origin_latitude) * scale_y
    denominator = dx * dx + dy * dy
    if denominator == 0:
        return math.hypot(px, py)
    projection = max(0.0, min(1.0, (px * dx + py * dy) / denominator))
    return math.hypot(px - projection * dx, py - projection * dy)


def _validate_coordinate(latitude: float, longitude: float) -> None:
    if not -90 <= latitude <= 90 or not -180 <= longitude <= 180:
        raise ValueError("coordinates are outside valid latitude/longitude ranges")


def _validate_limit(limit: int) -> None:
    if not 1 <= limit <= 5_000:
        raise ValueError("limit must be between 1 and 5000")


def _is_closed(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    text_value = (_string(value) or "").casefold()
    if not text_value or text_value in {"none", "null", "false", "no", "0", "open"}:
        return False
    return text_value in {"closed", "true", "yes", "1"} or bool(
        re.match(r"^\d{4}-\d{2}-\d{2}", text_value)
    )


def _string(value: Any) -> str | None:
    if value is None:
        return None
    text_value = str(value).strip()
    return text_value or None


def _required_text(value: Mapping[str, Any], keys: Sequence[str], label: str) -> str:
    for key in keys:
        item = value.get(key)
        if item is not None and str(item).strip():
            return str(item).strip()
    raise CorpusManifestError(f"corpus manifest {label} is required")


def _float(value: Any) -> float | None:
    if value is None:
        return None
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result if math.isfinite(result) else None


def _datetime(value: Any) -> datetime:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=UTC)
    if value is None:
        return datetime.now(UTC)
    parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


__all__ = [
    "CorpusLicense",
    "CorpusManifest",
    "CorpusDelta",
    "CorpusError",
    "CorpusManifestError",
    "CorpusPlace",
    "CorpusSchemaError",
    "FSQCorpus",
    "FSQParquetCorpus",
    "PlaceCorpus",
    "ingest_release",
    "load_corpus_manifest",
    "load_manifest",
]
