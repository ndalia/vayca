"""Inspect and query a cold FSQ Places Parquet release."""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict
from pathlib import Path
from typing import Any

SERVICE_ROOT = Path(__file__).resolve().parents[1]
if str(SERVICE_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(SERVICE_ROOT / "src"))

from vayca_agent.places.corpus import FSQParquetCorpus, load_corpus_manifest  # noqa: E402


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--manifest", help="validated JSON release manifest")
    source.add_argument("--release", help="Parquet release path or glob")
    parser.add_argument("--release-id", default=None)
    parser.add_argument("--provider", default="foursquare")
    parser.add_argument("--license-name")
    parser.add_argument("--license-url")
    parser.add_argument("--license-attribution")
    subparsers = parser.add_subparsers(dest="command", required=True)

    inspect_parser = subparsers.add_parser("inspect", help="read all release rows in a bbox")
    inspect_parser.add_argument(
        "--bbox",
        nargs=4,
        type=float,
        metavar=("MIN_LAT", "MIN_LON", "MAX_LAT", "MAX_LON"),
        required=True,
    )
    inspect_parser.add_argument("--limit", type=int, default=20)

    bbox_parser = subparsers.add_parser("bbox", help="query rows in a bbox")
    bbox_parser.add_argument(
        "--bbox",
        nargs=4,
        type=float,
        metavar=("MIN_LAT", "MIN_LON", "MAX_LAT", "MAX_LON"),
        required=True,
    )
    bbox_parser.add_argument("--category")
    bbox_parser.add_argument("--limit", type=int, default=100)

    radius_parser = subparsers.add_parser("radius", help="query nearest rows")
    radius_parser.add_argument("--latitude", type=float, required=True)
    radius_parser.add_argument("--longitude", type=float, required=True)
    radius_parser.add_argument("--radius-meters", type=float, required=True)
    radius_parser.add_argument("--category")
    radius_parser.add_argument("--limit", type=int, default=100)

    corridor_parser = subparsers.add_parser("corridor", help="query rows along a route")
    corridor_parser.add_argument(
        "--origin", nargs=2, type=float, metavar=("LAT", "LON"), required=True
    )
    corridor_parser.add_argument(
        "--destination", nargs=2, type=float, metavar=("LAT", "LON"), required=True
    )
    corridor_parser.add_argument("--max-detour-meters", type=float, required=True)
    corridor_parser.add_argument("--category")
    corridor_parser.add_argument("--limit", type=int, default=100)

    return parser


def _json_default(value: Any) -> str:
    return value.isoformat() if hasattr(value, "isoformat") else str(value)


def main(argv: list[str] | None = None) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    if args.manifest:
        corpus = load_corpus_manifest(args.manifest)
    else:
        license_values = (args.license_name, args.license_url, args.license_attribution)
        if not all(license_values):
            parser.error(
                "--release requires --license-name, --license-url, and --license-attribution"
            )
        corpus = FSQParquetCorpus(
            args.release,
            release_id=args.release_id,
            provider=args.provider,
            license_metadata={
                "name": args.license_name,
                "url": args.license_url,
                "attribution": args.license_attribution,
            },
        )
    if args.command in {"inspect", "bbox"}:
        min_latitude, min_longitude, max_latitude, max_longitude = args.bbox
        places = corpus.query_bbox(
            min_latitude,
            min_longitude,
            max_latitude,
            max_longitude,
            category=getattr(args, "category", None),
            limit=args.limit,
        )
    elif args.command == "radius":
        places = corpus.query_radius(
            args.latitude,
            args.longitude,
            args.radius_meters,
            category=args.category,
            limit=args.limit,
        )
    else:
        places = corpus.query_corridor(
            args.origin[0],
            args.origin[1],
            args.destination[0],
            args.destination[1],
            args.max_detour_meters,
            category=args.category,
            limit=args.limit,
        )
    print(json.dumps([asdict(place) for place in places], default=_json_default))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (OSError, RuntimeError, ValueError) as exc:
        raise SystemExit(f"places corpus query failed: {exc}") from exc
