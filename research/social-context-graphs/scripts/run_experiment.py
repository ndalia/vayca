"""Run one comparable recommendation experiment for any registered dataset."""

import argparse
import json
import os
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from _common import PROJECT_ROOT, project_path
from scg.config import load_config, setting
from scg.datasets import build_adapter, canonical_fingerprint, dataset_statistics
from scg.io import write_json, write_jsonl
from scg.recommendation import (
    CANDIDATE_SAMPLINGS,
    RECOMMENDATION_METHODS,
    RecommendationEngine,
    audit_recommendation_records,
    evaluate_recommendations,
    paired_method_comparisons,
    summarize_recommendation_records,
    temporal_user_splits,
    training_popularity,
)
from scg.recommendation.llm import ResponseCache, recommendation_client, rerank_recommendations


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


def _run_id(root: Path, dataset: str, fingerprint: str) -> tuple[str, Path]:
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    base = f"{stamp}-{dataset}-{fingerprint[:8]}"
    path = root / dataset / base
    suffix = 2
    while path.exists():
        path = root / dataset / f"{base}-{suffix}"
        suffix += 1
    return path.name, path


def _cache_dataset(dataset, path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    write_jsonl(path / "users.jsonl", dataset.users)
    write_jsonl(path / "items.jsonl", dataset.items)
    write_jsonl(path / "interactions.jsonl", dataset.interactions)
    write_jsonl(path / "relationships.jsonl", dataset.relationships)
    write_jsonl(path / "domains.jsonl", dataset.domains)
    write_json(path / "statistics.json", dataset_statistics(dataset))


def _markdown(stats: dict[str, Any], run_id: str) -> str:
    k = 10 if 10 in stats["k_values"] else stats["k_values"][0]
    lines = [
        "# Unified recommendation experiment",
        "",
        f"- Run: `{run_id}`",
        f"- Dataset: `{stats['dataset']}` (`{stats['dataset_version']}`)",
        f"- Users evaluated: `{stats['user_count']}`",
        f"- Candidate count: `{stats['candidate_count']}`",
        "",
        f"| Method | Recall@{k} | NDCG@{k} | MRR | Coverage | Novelty | Diversity |",
        "|---|---:|---:|---:|---:|---:|---:|",
    ]
    for method, values in stats["methods"].items():
        metrics = values["metrics"][str(k)]
        lines.append(
            f"| {method} | {metrics[f'recall@{k}']:.1%} | "
            f"{metrics[f'ndcg@{k}']:.1%} | {metrics['mrr']:.3f} | "
            f"{metrics['catalog_coverage']:.1%} | {metrics['novelty']:.2f} | "
            f"{metrics['diversity']:.1%} |"
        )
    lines.extend(
        [
            "",
            f"Metrics are leave-last-unique-item-out results over deterministic "
            f"{stats['negative_sampling']} negatives; per-user records are retained in "
            "`user_results.jsonl`. The structural leakage audit is recorded in "
            "`statistics.json`.",
            "",
        ]
    )
    return "\n".join(lines)


def _read_env_key(path: Path | None) -> str | None:
    if path is None:
        return None
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return None
    for line in lines:
        value = line.strip()
        if value.startswith("export "):
            value = value[7:].lstrip()
        if not value.startswith("OPENAI_API_KEY="):
            continue
        value = value.partition("=")[2].strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
            value = value[1:-1]
        return value or None
    return None


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dataset", choices=("yelp", "douban", "epinions"), required=True)
    parser.add_argument(
        "--model", choices=(*RECOMMENDATION_METHODS, "all"), default="relationship_aware"
    )
    parser.add_argument("--input-dir", help="Dataset directory; defaults to data/raw/<dataset>")
    parser.add_argument("--max-users", type=int)
    parser.add_argument("--candidate-count", type=int)
    parser.add_argument("--min-interactions", type=int)
    parser.add_argument("--negative-sampling", choices=CANDIDATE_SAMPLINGS, default="popularity")
    parser.add_argument("--seed", type=int)
    parser.add_argument("--k", nargs="+", type=int, default=[5, 10, 20])
    parser.add_argument("--bootstrap-samples", type=int, default=1000)
    parser.add_argument("--cache-dir", help="Canonical cache directory")
    parser.add_argument("--output-dir", help="Recommendation result directory")
    parser.add_argument("--llm", action="store_true", help="Rerank bounded candidates with an LLM")
    parser.add_argument("--llm-model", default="gpt-4.1-mini")
    parser.add_argument("--env-file", type=Path)
    parser.add_argument(
        "--prompt",
        choices=("history_only", "social_neighbors", "relationship_weighted", "graph_context"),
        default="relationship_weighted",
    )
    parser.add_argument("--llm-top-n", type=int, default=20)
    parser.add_argument("--response-cache", help="SQLite response cache path")
    args = parser.parse_args()

    config = load_config(PROJECT_ROOT)
    seed = args.seed if args.seed is not None else int(setting(config, "seed", default=42))
    config["seed"] = seed
    input_dir = project_path(args.input_dir, f"data/raw/{args.dataset}")
    cache_dir = project_path(args.cache_dir, f"data/processed/canonical/{args.dataset}")
    output_root = project_path(args.output_dir, "results/recommendation")
    dataset = build_adapter(args.dataset, input_dir, config).load()
    _cache_dataset(dataset, cache_dir)
    fingerprint = canonical_fingerprint(dataset)
    min_interactions = args.min_interactions or int(
        setting(config, "recommendation", "min_interactions", default=3)
    )
    candidates = args.candidate_count or int(
        setting(config, "recommendation", "candidate_count", default=50)
    )
    methods = RECOMMENDATION_METHODS if args.model == "all" else (args.model,)
    splits = temporal_user_splits(dataset, min_interactions)
    train_popularity = training_popularity(splits)
    engine = RecommendationEngine(dataset, splits, config)
    metrics, user_results = evaluate_recommendations(
        dataset,
        splits,
        engine,
        methods=methods,
        k_values=tuple(args.k),
        candidate_count=candidates,
        seed=seed,
        max_users=args.max_users,
        bootstrap_samples=args.bootstrap_samples,
        negative_sampling=args.negative_sampling,
    )
    llm_records = []
    llm_method_name: str | None = None
    llm_metadata: dict[str, Any] = {"enabled": False}
    if args.llm:
        api_key = os.environ.get("OPENAI_API_KEY") or _read_env_key(args.env_file)
        if not api_key:
            raise SystemExit("OPENAI_API_KEY must be set in the process environment or --env-file")
        base_method = "relationship_aware" if args.model == "all" else args.model
        cache_path = project_path(args.response_cache, ".cache/recommendation.sqlite")
        cache = ResponseCache(cache_path)
        try:
            client = recommendation_client(api_key, args.llm_model)
            llm_method_name = f"{base_method}+llm"
            llm_records = rerank_recommendations(
                dataset,
                splits,
                engine,
                client,
                cache,
                PROJECT_ROOT / "prompts" / f"{args.prompt}.md",
                base_method=base_method,
                candidate_count=candidates,
                top_n=args.llm_top_n,
                seed=seed,
                user_ids=sorted(
                    result.user_id
                    for result in user_results
                    if result.method == base_method
                ),
                negative_sampling=args.negative_sampling,
            )
        finally:
            cache.close()
        llm_stats = summarize_recommendation_records(
            dataset,
            llm_records,
            tuple(args.k),
            popularity_counts=train_popularity,
        )
        metrics["methods"].update(llm_stats["methods"])
        all_methods = (*methods, llm_method_name)
        all_records = [*user_results, *llm_records]
        metrics["paired_comparisons"] = paired_method_comparisons(
            all_records,
            all_methods,
            tuple(args.k),
            seed=int(setting(config, "seed", default=42)),
            bootstrap_samples=args.bootstrap_samples,
        )
        metrics["leakage_audit"] = audit_recommendation_records(
            dataset, splits, all_records
        )
        llm_metadata = {
            "enabled": True,
            "model": args.llm_model,
            "prompt": args.prompt,
            "top_n": args.llm_top_n,
            "response_cache": str(cache_path),
        }
    run_id, run_dir = _run_id(output_root, args.dataset, fingerprint)
    run_dir.mkdir(parents=True, exist_ok=False)
    stats = {
        **metrics,
        "run_id": run_id,
        "dataset_fingerprint": fingerprint,
        "dataset_statistics": dataset_statistics(dataset),
        "eligible_users_before_cap": len(splits),
        "model": args.model,
        "git_commit": _git_commit(),
        "llm": llm_metadata,
    }
    write_json(run_dir / "statistics.json", stats)
    write_jsonl(
        run_dir / "user_results.jsonl",
        [result.as_dict() for result in [*user_results, *llm_records]],
    )
    write_json(
        run_dir / "run_metadata.json",
        {
            "run_id": run_id,
            "created_at": datetime.now(UTC).isoformat(),
            "dataset": args.dataset,
            "dataset_version": dataset.dataset_version,
            "dataset_fingerprint": fingerprint,
            "model": args.model,
            "methods": [*methods, *([llm_method_name] if llm_method_name else [])],
            "min_interactions": min_interactions,
            "candidate_count": candidates,
            "negative_sampling": args.negative_sampling,
            "k_values": args.k,
            "bootstrap_samples": args.bootstrap_samples,
            "max_users": args.max_users,
            "seed": seed,
            "llm": llm_metadata,
            "config": config,
            "git_commit": _git_commit(),
        },
    )
    (run_dir / "report.md").write_text(_markdown(stats, run_id), encoding="utf-8")
    print(
        json.dumps(
            {
                "run_id": run_id,
                "run_dir": str(run_dir),
                "dataset": args.dataset,
                "eligible_users": len(splits),
                "methods": [*methods, *(record.method for record in llm_records[:1])],
                "metrics": metrics["methods"],
            },
            indent=2,
            sort_keys=True,
        )
    )


if __name__ == "__main__":
    main()
