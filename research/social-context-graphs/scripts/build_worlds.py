"""Build bounded, pseudonymized ego worlds and split them by focal user."""

import argparse
import json

from _common import PROJECT_ROOT, project_path
from scg.config import load_config
from scg.data.preprocess import dataset_fingerprint
from scg.io import read_parquet, write_json, write_worlds
from scg.worlds.builder import build_ego_worlds
from scg.worlds.split import assert_no_split_leakage, split_worlds


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--processed-dir", help="Normalized/generated table directory")
    args = parser.parse_args()
    config = load_config(PROJECT_ROOT)
    processed = project_path(args.processed_dir, str(config["outputs"]["processed_dir"]))
    ratings = read_parquet(processed / "ratings.parquet")
    social = read_parquet(processed / "social_edges.parquet")
    affinities = read_parquet(processed / "domain_affinities.parquet")
    domains = ratings[["domain_id"]].drop_duplicates().sort_values("domain_id")
    worlds = build_ego_worlds(
        ratings,
        social,
        affinities,
        config,
        dataset_fingerprint(ratings, social, domains),
    )
    write_worlds(processed / "worlds.jsonl", worlds)
    splits = split_worlds(worlds, config)
    assert_no_split_leakage(splits)
    write_json(
        processed / "world_splits.json",
        {name: [world.world_id for world in values] for name, values in splits.items()},
    )
    print(
        json.dumps(
            {
                "worlds": len(worlds),
                "splits": {name: len(values) for name, values in splits.items()},
            }
        )
    )


if __name__ == "__main__":
    main()
