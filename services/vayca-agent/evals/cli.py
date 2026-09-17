"""Small offline entry points; no production credentials or writes are required."""

import argparse
import json
import subprocess
import sys
from pathlib import Path

from .replan_evaluation import _report


def generation_checks() -> dict:
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-q",
            "tests/services/test_sightseeing.py",
            "tests/recommendation/test_golden.py",
            "tests/recommendation/test_route_golden.py",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    return {
        "status": "passed" if result.returncode == 0 else "failed",
        "scope": "existing deterministic generation and provider-fixture regressions",
        "model_calls": 0,
        "estimated_cost": "0",
        "output": result.stdout,
        "errors": result.stderr,
        "new_generation_prompt_benchmark": "not implemented",
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["replanning", "trip-generation", "all", "compare"])
    parser.add_argument("reports", nargs="*", type=Path)
    parser.add_argument("--suite", choices=["smoke", "small", "standard"], default="standard")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if args.command == "compare":
        if len(args.reports) != 2:
            parser.error("compare requires baseline and candidate benchmark JSON paths")
        baseline, candidate = [json.loads(path.read_text()) for path in args.reports]
        a, b = baseline.get("metrics", {}), candidate.get("metrics", {})
        same = {row["case_id"]: row["case_hash"] for row in baseline.get("cases", [])} == {
            row["case_id"]: row["case_hash"] for row in candidate.get("cases", [])
        }
        output = {
            "same_cases": same and bool(baseline.get("cases")),
            "metric_deltas": {
                key: b[key] - value
                for key, value in a.items()
                if type(value) in {int, float} and type(b.get(key)) in {int, float}
            },
            "production_activated": False,
            "promotion": "Not evaluated: this command compares observed selection metrics only.",
        }
        passed = output["same_cases"]
    else:
        output = {}
        if args.command in {"replanning", "all"}:
            output["replanning"] = _report(args.suite, 17)
        if args.command in {"trip-generation", "all"}:
            output["trip-generation"] = generation_checks()
        passed = all(
            row.get("status") == "passed"
            if key == "trip-generation"
            else row["metrics"]["failed_cases"] == 0
            for key, row in output.items()
        )
        if args.command != "all":
            output = output[args.command]
    text = json.dumps(output, indent=2, sort_keys=True, default=str) + "\n"
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(text)
    print(text, end="")
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
