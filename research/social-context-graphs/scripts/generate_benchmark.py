"""Generate and validate the structured Phase I benchmark."""

import argparse
import json

from _common import PROJECT_ROOT, project_path
from scg.benchmark.generate import generate_questions
from scg.benchmark.validate import validate_questions
from scg.config import load_config
from scg.io import read_json, read_parquet, read_worlds, write_json, write_jsonl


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
    questions = generate_questions(worlds, affinities, config)
    split_questions = {
        name: [question for question in questions if question.world_id in set(world_ids)]
        for name, world_ids in split_ids.items()
    }
    for name, values in split_questions.items():
        write_jsonl(benchmark / f"{name}.jsonl", values)
    stats = validate_questions(split_questions, worlds, ratings, affinities, config)
    write_json(
        PROJECT_ROOT / str(config["outputs"]["results_dir"]) / "benchmark_statistics.json", stats
    )
    print(json.dumps(stats, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
