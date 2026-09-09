"""Run the offline Phase II memory-baseline comparison."""

import argparse
import json
import subprocess
from datetime import UTC, datetime

from _common import PROJECT_ROOT, project_path
from scg.config import load_config
from scg.experiments.phase2 import evaluate_phase2, phase2_markdown, summarize_phase2
from scg.io import read_json, read_jsonl, read_worlds, write_json, write_jsonl
from scg.schema import BenchmarkQuestion


def _git_commit() -> str:
    try:
        return subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=PROJECT_ROOT,
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return "unknown"


def _run_id(results_root):
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    base = f"{stamp}-phase2"
    path = results_root / "phase2" / base
    suffix = 2
    while path.exists():
        path = results_root / "phase2" / f"{base}-{suffix}"
        suffix += 1
    return path.name, path


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--processed-dir", help="Generated Phase I table directory")
    parser.add_argument("--benchmark-dir", help="Generated benchmark directory")
    parser.add_argument("--output-dir", help="Results directory")
    args = parser.parse_args()

    config = load_config(PROJECT_ROOT)
    processed_dir = project_path(args.processed_dir, str(config["outputs"]["processed_dir"]))
    benchmark_dir = project_path(args.benchmark_dir, str(config["outputs"]["benchmark_dir"]))
    results_root = project_path(args.output_dir, str(config["outputs"]["results_dir"]))
    worlds = read_worlds(processed_dir / "worlds.jsonl")
    split_questions = {
        split: [
            BenchmarkQuestion.model_validate(record)
            for record in read_jsonl(benchmark_dir / f"{split}.jsonl")
        ]
        for split in ("train", "dev", "test")
    }
    run_id, run_dir = _run_id(results_root)
    results = evaluate_phase2(worlds, split_questions, config, run_id)
    stats = summarize_phase2(results, split_questions)
    viability_path = results_root / "data_viability.json"
    if viability_path.exists():
        viability = read_json(viability_path)
        stats["source"] = viability.get("source")
        stats["dataset_fingerprint"] = viability.get("dataset_fingerprint")
    stats["run_id"] = run_id
    run_dir.mkdir(parents=True, exist_ok=False)
    write_jsonl(run_dir / "results.jsonl", results)
    write_json(run_dir / "statistics.json", stats)
    write_json(
        run_dir / "run_metadata.json",
        {
            "run_id": run_id,
            "phase": "II",
            "created_at": datetime.now(UTC).isoformat(),
            "git_commit": _git_commit(),
            "reasoner": stats["reasoner"],
            "config": config,
        },
    )
    write_json(results_root / "phase2_statistics.json", stats)
    (results_root / "phase2_report.md").write_text(
        phase2_markdown(stats, run_id), encoding="utf-8"
    )
    print(
        json.dumps(
            {
                "run_id": run_id,
                "run_dir": str(run_dir),
                "question_count": stats["question_count"],
                "architectures": list(stats["architectures"]),
            },
            indent=2,
            sort_keys=True,
        )
    )


if __name__ == "__main__":
    main()
