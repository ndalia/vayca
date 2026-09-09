"""Run the complete Phase I pipeline without starting any VAYCA service."""

import argparse
import json

from _common import project_path
from scg.pipeline import run_phase1


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--fixture", action="store_true", help="Use the committed local synthetic fixture"
    )
    parser.add_argument("--input-dir", help="Directory containing local Epinions files")
    args = parser.parse_args()
    if args.fixture and args.input_dir:
        parser.error("choose --fixture or --input-dir")
    input_dir = project_path(
        args.input_dir, "data/raw/synthetic" if args.fixture else "data/raw/epinions"
    )
    source = "synthetic_fixture" if args.fixture else "epinions"
    result = run_phase1(project_path(None, "."), input_dir, source)
    print(
        json.dumps(
            {"run_id": result["run_id"], "run_dir": result["run_dir"], **result["benchmark_stats"]},
            indent=2,
            sort_keys=True,
        )
    )


if __name__ == "__main__":
    main()
