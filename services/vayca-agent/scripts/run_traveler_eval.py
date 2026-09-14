"""Run the protected traveler suite through the private Agent Lab."""

from __future__ import annotations

import argparse
import json
from uuid import UUID

from vayca_agent.config import get_settings
from vayca_agent.logging import run_process


async def run(
    mode: str,
    case_ids: list[str],
    *,
    calibration_ok: bool,
    as_json: bool,
    execution_mode: str = "mock",
    judge_mode: str | None = None,
    purpose: str = "regression",
    session_id: UUID | None = None,
    calibration_id: UUID | None = None,
) -> int:
    from vayca_agent.main import _default_container
    from vayca_agent.services.agent_lab import AgentLab

    container = await _default_container(get_settings())
    try:
        result = await AgentLab(container.coordinator).evaluate(
            mode=mode,
            case_ids=case_ids or None,
            session_id=session_id,
            calibration_ok=calibration_ok,
            execution_mode=execution_mode,
            judge_mode=judge_mode,
            purpose=purpose,
            calibration_id=calibration_id,
        )
    finally:
        await container.aclose()
    if as_json:
        print(json.dumps(result, indent=2, sort_keys=True, default=str))
    else:
        print(f"{result['status']} {result['suite_id']} ({result['mode']})")
        for evaluation in result["evaluations"]:
            score = evaluation["quality_score"] or "-"
            print(
                f"  {evaluation['status']} {evaluation['case_id']} "
                f"hard_passed={evaluation['hard_passed']} quality={score}"
            )
    hard_passed = bool(result["evaluations"]) and all(
        evaluation["hard_passed"] for evaluation in result["evaluations"]
    )
    return 0 if result["status"] == "passed" and hard_passed else 1


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=("mock", "ollama", "openai_compare"), default="mock")
    parser.add_argument("--case", action="append", dest="case_ids", default=[])
    parser.add_argument("--calibration-ok", action="store_true")
    parser.add_argument("--execution-mode", choices=("mock", "live"), default="mock")
    parser.add_argument("--judge-mode", choices=("none", "openai", "ollama"))
    parser.add_argument("--purpose", choices=("regression", "replay"), default="regression")
    parser.add_argument("--session-id", type=UUID)
    parser.add_argument("--calibration-id", type=UUID)
    parser.add_argument("--json", action="store_true", dest="as_json")
    args = parser.parse_args()
    run_process(
        run(
            args.mode,
            args.case_ids,
            calibration_ok=args.calibration_ok,
            as_json=args.as_json,
            execution_mode=args.execution_mode,
            judge_mode=args.judge_mode,
            purpose=args.purpose,
            session_id=args.session_id,
            calibration_id=args.calibration_id,
        )
    )


if __name__ == "__main__":
    main()
