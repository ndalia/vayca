"""Focused cold-corpus behavior tests."""

from __future__ import annotations

import json

import duckdb
import pytest

from vayca_agent.places.corpus import (
    CorpusManifestError,
    FSQParquetCorpus,
    load_corpus_manifest,
    load_manifest,
)


def _release(path, rows) -> None:
    connection = duckdb.connect(database=":memory:")
    try:
        connection.execute(
            """
            CREATE TABLE places (
                fsq_place_id VARCHAR,
                name VARCHAR,
                latitude DOUBLE,
                longitude DOUBLE,
                address VARCHAR,
                locality VARCHAR,
                categories VARCHAR[],
                website VARCHAR,
                phone VARCHAR,
                date_closed VARCHAR
            )
            """
        )
        for row in rows:
            connection.execute(
                "INSERT INTO places VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                row,
            )
        connection.execute("COPY places TO ? (FORMAT PARQUET)", [str(path)])
    finally:
        connection.close()


def test_release_queries_are_bounded_and_normalized(tmp_path):
    release = tmp_path / "release.parquet"
    _release(
        release,
        [
            (
                "fsq-cafe",
                "Cafe A",
                47.6000,
                -122.3300,
                "1 Main St",
                "Seattle",
                ["Coffee Shop"],
                "https://cafe.example",
                "+1 206 555 0001",
                None,
            ),
            (
                "fsq-museum",
                "Museum B",
                47.6100,
                -122.3300,
                "2 Main St",
                "Seattle",
                ["Museum"],
                None,
                None,
                None,
            ),
            (
                "fsq-closed",
                "Closed C",
                47.6000,
                -122.3300,
                None,
                "Seattle",
                ["Coffee Shop"],
                None,
                None,
                "2026-01-01",
            ),
        ],
    )
    corpus = FSQParquetCorpus(release, release_id="2026-01")

    bbox = corpus.query_bbox(47.59, -122.34, 47.62, -122.32)
    assert [item.fsq_place_id for item in bbox] == ["fsq-cafe", "fsq-museum"]
    assert (
        corpus.query_bbox(47.59, -122.34, 47.62, -122.32, category="museum")[0].name == "Museum B"
    )
    assert [item.fsq_place_id for item in corpus.query_radius(47.6000, -122.3300, 200)] == [
        "fsq-cafe"
    ]
    assert [
        item.fsq_place_id for item in corpus.query_corridor(47.59, -122.33, 47.62, -122.33, 200)
    ] == [
        "fsq-cafe",
        "fsq-museum",
    ]
    assert corpus.get_place("fsq-cafe").release_id == "2026-01"


def test_manifest_requires_license_attestation_and_carries_it_to_rows(tmp_path):
    release = tmp_path / "release.parquet"
    _release(
        release,
        [
            (
                "licensed-cafe",
                "Licensed Cafe",
                47.60,
                -122.33,
                None,
                "Seattle",
                ["Cafe"],
                None,
                None,
                None,
            )
        ],
    )
    base = {
        "release_path": str(release),
        "release_id": "licensed-2026",
        "provider": "foursquare",
        "delta_paths": [],
    }
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps(base), encoding="utf-8")
    with pytest.raises(CorpusManifestError, match="license metadata"):
        load_manifest(manifest)

    base["license"] = {
        "name": "Source license",
        "url": "https://example.com/license",
        "attribution": "Source attribution",
    }
    manifest.write_text(json.dumps(base), encoding="utf-8")
    corpus = load_corpus_manifest(manifest)
    assert corpus.license_verified
    assert corpus.get_place("licensed-cafe").license_metadata["name"] == "Source license"


def test_deltas_apply_in_order_and_preserve_history(tmp_path):
    release = tmp_path / "release.parquet"
    newer = tmp_path / "newer.parquet"
    _release(
        release,
        [
            ("a", "Alpha", 47.60, -122.33, None, "Seattle", ["Cafe"], None, None, None),
            ("b", "Bravo", 47.61, -122.33, None, "Seattle", ["Cafe"], None, None, None),
        ],
    )
    _release(
        newer,
        [
            ("d", "Delta", 47.62, -122.33, None, "Seattle", ["Cafe"], None, None, None),
        ],
    )
    corpus = FSQParquetCorpus(release, release_id="r1")
    corpus.apply_delta(
        [
            {"action": "update", "fsq_place_id": "a", "name": "Alpha Updated"},
            {
                "action": "add",
                "fsq_place_id": "c",
                "name": "Charlie",
                "latitude": 47.60,
                "longitude": -122.33,
                "categories": ["Cafe"],
            },
            {"action": "remove", "fsq_place_id": "b"},
            {"action": "merge", "fsq_place_id": "a", "redirect_to": "c"},
        ]
    )
    assert corpus.get_place("a") is None
    assert corpus.redirect_for("a") == "c"
    assert corpus.get_place("c").name == "Charlie"
    assert [item.action for item in corpus.history("a")] == ["update", "merge"]

    corpus.ingest_release(newer, release_id="r2")
    assert corpus.get_place("d").name == "Delta"
    assert corpus.get_place("a") is None
    assert len(corpus.history("a")) == 2
