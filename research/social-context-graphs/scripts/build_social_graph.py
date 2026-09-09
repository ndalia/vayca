"""Build domain-conditioned derived SCG edges from normalized tables."""

import argparse
import json

from _common import PROJECT_ROOT, project_path
from scg.config import load_config
from scg.graph.affinity import compute_affinities
from scg.io import read_parquet, write_parquet


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--processed-dir", help="Normalized/generated table directory")
    args = parser.parse_args()
    config = load_config(PROJECT_ROOT)
    processed = project_path(args.processed_dir, str(config["outputs"]["processed_dir"]))
    ratings = read_parquet(processed / "ratings.parquet")
    social = read_parquet(processed / "social_edges.parquet")
    affinities = compute_affinities(ratings, social, config)
    write_parquet(affinities, processed / "domain_affinities.parquet")
    print(json.dumps({"affinity_rows": len(affinities)}))


if __name__ == "__main__":
    main()
