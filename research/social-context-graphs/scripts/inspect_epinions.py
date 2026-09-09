"""Print Epinions health, overlap, and cross-domain viability statistics."""

import argparse
import json

from _common import PROJECT_ROOT, project_path
from scg.config import load_config
from scg.data.preprocess import dataset_fingerprint, load_and_normalize
from scg.evaluation.reporting import build_viability_stats
from scg.graph.affinity import compute_affinities, compute_pair_metrics


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--input-dir", help="Directory containing local Epinions files")
    args = parser.parse_args()
    config = load_config(PROJECT_ROOT)
    ratings, social, domains = load_and_normalize(
        project_path(args.input_dir, "data/raw/epinions"), config
    )
    affinities = compute_affinities(ratings, social, config)
    stats = build_viability_stats(
        ratings,
        social,
        compute_pair_metrics(ratings, social),
        affinities,
        [],
        {"total_questions": 0},
        config,
        "epinions",
        dataset_fingerprint(ratings, social, domains),
    )
    print(json.dumps(stats, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
