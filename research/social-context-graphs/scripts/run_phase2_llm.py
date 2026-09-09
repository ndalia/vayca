"""Run an explicit, model-backed Phase II evaluation."""

import argparse
import json
import os
import subprocess
from datetime import UTC, datetime
from pathlib import Path

from _common import PROJECT_ROOT, project_path
from scg.config import load_config
from scg.experiments.model_backed import (
    ARCHITECTURES,
    OllamaChatClient,
    OpenAIResponsesClient,
    evaluate_phase2_llm,
    phase2_llm_markdown,
    summarize_phase2_llm,
)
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


def _run_id(results_root, provider: str):
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    base = f"{stamp}-{provider}-phase2"
    path = results_root / "phase2-llm" / base
    suffix = 2
    while path.exists():
        path = results_root / "phase2-llm" / f"{base}-{suffix}"
        suffix += 1
    return path.name, path


def _read_env_key(path: Path) -> str | None:
    """Read only OPENAI_API_KEY without executing or printing the env file."""

    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return None
    for line in lines:
        entry = line.strip()
        if entry.startswith("export "):
            entry = entry[7:].lstrip()
        if not entry.startswith("OPENAI_API_KEY="):
            continue
        value = entry.partition("=")[2].strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
            value = value[1:-1]
        return value or None
    return None


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--provider", choices=("openai", "ollama"), default="openai")
    parser.add_argument("--model")
    parser.add_argument("--base-url", default="https://api.openai.com/v1")
    parser.add_argument("--ollama-host", default="http://127.0.0.1:11434")
    parser.add_argument("--env-file", type=Path)
    parser.add_argument("--splits", nargs="+", choices=("train", "dev", "test"), default=["test"])
    parser.add_argument("--question-limit", type=int)
    parser.add_argument("--architectures", nargs="+", choices=ARCHITECTURES, default=ARCHITECTURES)
    parser.add_argument(
        "--redact-derived-values",
        action="store_true",
        help="Remove SCG affinity values, support, and confidence from model-facing text",
    )
    parser.add_argument("--processed-dir", help="Generated Phase I table directory")
    parser.add_argument("--benchmark-dir", help="Generated benchmark directory")
    parser.add_argument("--output-dir", help="Results directory")
    args = parser.parse_args()

    model = args.model or ("gpt-4.1-mini" if args.provider == "openai" else "qwen3:8b")
    if args.provider == "openai":
        api_key = os.environ.get("OPENAI_API_KEY") or (
            _read_env_key(args.env_file) if args.env_file else None
        )
        if not api_key:
            raise SystemExit("OPENAI_API_KEY must be set in the process environment")
    else:
        api_key = None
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
        for split in args.splits
    }
    run_id, run_dir = _run_id(results_root, args.provider)
    client = (
        OpenAIResponsesClient(api_key=api_key, model=model, base_url=args.base_url)
        if args.provider == "openai"
        else OllamaChatClient(model=model, base_url=args.ollama_host)
    )
    results = evaluate_phase2_llm(
        worlds,
        split_questions,
        config,
        client,
        run_id,
        tuple(args.architectures),
        args.question_limit,
        args.redact_derived_values,
    )
    stats = summarize_phase2_llm(
        results,
        split_questions,
        client.model,
        args.redact_derived_values,
        reasoner=client.reasoner,
    )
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
            "provider": args.provider,
            "model": client.model,
            "base_url": client.base_url,
            "splits": args.splits,
            "question_limit_per_split": args.question_limit,
            "architectures": args.architectures,
            "redact_derived_values": args.redact_derived_values,
            "config": config,
        },
    )
    write_json(results_root / "phase2-llm" / "latest_statistics.json", stats)
    (results_root / "phase2-llm" / "latest_report.md").write_text(
        phase2_llm_markdown(stats, run_id), encoding="utf-8"
    )
    print(
        json.dumps(
            {
                "run_id": run_id,
                "run_dir": str(run_dir),
                "question_count": stats["question_count"],
                "provider": args.provider,
                "model": client.model,
                "architectures": list(args.architectures),
                "accuracy": {
                    architecture: stats["architectures"][architecture]["accuracy"]
                    for architecture in args.architectures
                },
            },
            indent=2,
            sort_keys=True,
        )
    )


if __name__ == "__main__":
    main()
