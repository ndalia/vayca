"""Replay exported Agent Lab JSONL cases through fresh synthetic sessions."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from evals.conversation import replay_cases
from evals.regression import load_jsonl

from vayca_agent.config import get_settings
from vayca_agent.logging import run_process


async def run(path: Path, *, mode: str, as_json: bool) -> int:
    from vayca_agent.main import _default_container

    cases = [case.to_eval_case() for case in load_jsonl(path.read_text())]
    container = await _default_container(get_settings())
    try:
        reports = await replay_cases(container.coordinator, cases, mode=mode)
    finally:
        await container.aclose()
    if as_json:
        print(json.dumps(reports, indent=2, sort_keys=True, default=str))
    else:
        for report in reports:
            print(
                f"{report['case_id']}: {'PASS' if report['passed'] else 'FAIL'} "
                f"category={report['failure_category'] or '-'} "
                f"latency_ms={report['latency_ms']} cost={report['estimated_cost']}"
            )
    return 0 if all(report["passed"] for report in reports) else 1


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cases", type=Path, required=True)
    parser.add_argument("--mode", choices=("mock", "live"), default="mock")
    parser.add_argument("--json", action="store_true", dest="as_json")
    args = parser.parse_args()
    run_process(run(args.cases, mode=args.mode, as_json=args.as_json))


if __name__ == "__main__":
    main()
