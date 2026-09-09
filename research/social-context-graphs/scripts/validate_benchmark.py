"""Run all benchmark integrity checks against generated artifacts."""

import argparse
import json

from _common import PROJECT_ROOT, project_path
from scg.benchmark.validate import validate_questions
from scg.config import load_config
from scg.io import read_json, read_jsonl, read_parquet, read_worlds
from scg.schema import BenchmarkQuestion


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--processed-dir", help="Normalized/generated table directory")
    parser.add_argument("--benchmark-dir", help="JSONL output directory")
    args = parser.parse_args()
    config = load_config(PROJECT_ROOT)
    processed = project_path(args.processed_dir, str(config["outputs"]["processed_dir"]))
    benchmark = project_path(args.benchmark_dir, str(config["outputs"]["benchmark_dir"]))
    ratings = read_parquet(processed / "ratings.parquet")
    affinities = read_parquet(processed / "domain_affinities.parquet")
    worlds = read_worlds(processed / "worlds.jsonl")
    split_ids = read_json(processed / "world_splits.json")
    split_questions = {
        name: [
            BenchmarkQuestion.model_validate(record)
            for record in read_jsonl(benchmark / f"{name}.jsonl")
        ]
        for name in split_ids
    }
    stats = validate_questions(split_questions, worlds, ratings, affinities, config)
    print(json.dumps(stats, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
