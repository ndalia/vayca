"""Audit a Phase II run for imbalance, paired uncertainty, and label leakage."""

import argparse
import json
from pathlib import Path

from _common import PROJECT_ROOT, project_path
from scg.config import load_config
from scg.experiments.audit import audit_markdown, audit_results, compare_architecture_runs
from scg.io import read_jsonl, write_json
from scg.schema import BenchmarkQuestion, ExperimentResult


def _read_results(path: Path) -> list[ExperimentResult]:
    return [ExperimentResult.model_validate(record) for record in read_jsonl(path)]


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--run", type=Path, required=True, help="Original results.jsonl")
    parser.add_argument("--redacted-run", type=Path, help="Label-blind SCG control results.jsonl")
    parser.add_argument("--benchmark-dir", help="Generated benchmark directory")
    parser.add_argument("--split", choices=("train", "dev", "test"), default="test")
    parser.add_argument("--output-dir", help="Audit output directory")
    args = parser.parse_args()

    config = load_config(PROJECT_ROOT)
    benchmark_dir = project_path(args.benchmark_dir, str(config["outputs"]["benchmark_dir"]))
    output_dir = project_path(
        args.output_dir, str(config["outputs"]["results_dir"]) + "/phase2-llm/bias-audit"
    )
    questions = [
        BenchmarkQuestion.model_validate(record)
        for record in read_jsonl(benchmark_dir / f"{args.split}.jsonl")
    ]
    results = _read_results(args.run)
    audit = audit_results(results, questions)
    control = None
    if args.redacted_run:
        control = compare_architecture_runs(results, _read_results(args.redacted_run))
        control["control_run_id"] = args.redacted_run.parent.name
        audit["label_blind_control"] = control
    run_id = results[0].experiment_id if results else args.run.parent.name
    audit["original_run_id"] = run_id
    write_json(output_dir / "bias_audit.json", audit)
    (output_dir / "bias_audit.md").write_text(
        audit_markdown(audit, run_id, control), encoding="utf-8"
    )
    print(
        json.dumps(
            {
                "run_id": run_id,
                "output_dir": str(output_dir),
                "question_count": audit["question_count"],
                "architectures": audit["architectures"],
                "label_blind_control": control,
            },
            indent=2,
            sort_keys=True,
        )
    )


if __name__ == "__main__":
    main()
