"""Normalize local Epinions-style files into Parquet."""

import argparse
import json

from _common import PROJECT_ROOT, project_path
from scg.config import load_config
from scg.data.preprocess import load_and_normalize
from scg.io import write_parquet


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--input-dir", help="Directory containing local Epinions files")
    parser.add_argument("--output-dir", help="Generated Parquet directory")
    args = parser.parse_args()
    config = load_config(PROJECT_ROOT)
    ratings, social, domains = load_and_normalize(
        project_path(args.input_dir, "data/raw/epinions"), config
    )
    output = project_path(args.output_dir, str(config["outputs"]["processed_dir"]))
    write_parquet(ratings, output / "ratings.parquet")
    write_parquet(social, output / "social_edges.parquet")
    write_parquet(domains, output / "domains.parquet")
    print(
        json.dumps({"ratings": len(ratings), "social_edges": len(social), "domains": len(domains)})
    )


if __name__ == "__main__":
    main()
