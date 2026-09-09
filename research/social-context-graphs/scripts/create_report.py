"""Rebuild the Markdown and JSON viability report from current artifacts."""

import argparse
import json

from _common import PROJECT_ROOT
from scg.config import load_config
from scg.data.preprocess import dataset_fingerprint
from scg.evaluation.reporting import build_viability_stats, viability_markdown
from scg.graph.affinity import compute_pair_metrics
from scg.io import read_json, read_parquet, read_worlds, write_json


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--source", default="epinions")
    args = parser.parse_args()
    config = load_config(PROJECT_ROOT)
    processed = PROJECT_ROOT / str(config["outputs"]["processed_dir"])
    results = PROJECT_ROOT / str(config["outputs"]["results_dir"])
    ratings = read_parquet(processed / "ratings.parquet")
    social = read_parquet(processed / "social_edges.parquet")
    domains = read_parquet(processed / "domains.parquet")
    affinities = read_parquet(processed / "domain_affinities.parquet")
    worlds = read_worlds(processed / "worlds.jsonl")
    benchmark_stats = read_json(results / "benchmark_statistics.json")
    stats = build_viability_stats(
        ratings,
        social,
        compute_pair_metrics(ratings, social),
        affinities,
        worlds,
        benchmark_stats,
        config,
        args.source,
        dataset_fingerprint(ratings, social, domains),
    )
    write_json(results / "data_viability.json", stats)
    (results / "data_viability.md").write_text(viability_markdown(stats), encoding="utf-8")
    print(json.dumps(stats, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
