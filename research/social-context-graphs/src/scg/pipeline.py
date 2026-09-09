"""One-call Phase I pipeline used by the researcher-facing scripts."""

import importlib.metadata
import platform
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from scg.benchmark.generate import generate_questions
from scg.benchmark.validate import validate_questions
from scg.config import load_config
from scg.data.preprocess import dataset_fingerprint, load_and_normalize
from scg.evaluation.reporting import build_viability_stats, viability_markdown
from scg.graph.affinity import compute_affinities, compute_pair_metrics
from scg.io import write_json, write_jsonl, write_parquet, write_worlds
from scg.worlds.builder import build_ego_worlds
from scg.worlds.split import assert_no_split_leakage, split_worlds


def _git_commit(project_root: Path) -> str:
    try:
        return subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=project_root,
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return "unknown"


def _version_available(name: str) -> bool:
    try:
        importlib.metadata.version(name)
        return True
    except importlib.metadata.PackageNotFoundError:
        return False


def _package_versions() -> dict[str, str]:
    names = [
        "numpy",
        "pandas",
        "pyarrow",
        "scipy",
        "scikit-learn",
        "networkx",
        "pydantic",
        "pyyaml",
        "pytest",
    ]
    return {name: importlib.metadata.version(name) for name in names if _version_available(name)}


def _new_run_dir(results_dir: Path, fingerprint: str) -> tuple[str, Path]:
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    base = f"{stamp}-{fingerprint[:8]}"
    run_id, path = base, results_dir / "runs" / base
    suffix = 2
    while path.exists():
        run_id, path = f"{base}-{suffix}", results_dir / "runs" / f"{base}-{suffix}"
        suffix += 1
    path.mkdir(parents=True, exist_ok=False)
    return run_id, path


def run_phase1(project_root: Path, input_dir: Path, source_label: str) -> dict[str, Any]:
    """Run normalization through benchmark validation and write reproducible artifacts."""

    config = load_config(project_root)
    ratings, social_edges, domains = load_and_normalize(input_dir, config)
    fingerprint = dataset_fingerprint(ratings, social_edges, domains)
    results_dir = project_root / str(config["outputs"]["results_dir"])
    run_id, run_dir = _new_run_dir(results_dir, fingerprint)
    processed_dir = project_root / str(config["outputs"]["processed_dir"])
    benchmark_dir = project_root / str(config["outputs"]["benchmark_dir"])
    write_parquet(ratings, processed_dir / "ratings.parquet")
    write_parquet(social_edges, processed_dir / "social_edges.parquet")
    write_parquet(domains, processed_dir / "domains.parquet")

    pair_metrics = compute_pair_metrics(ratings, social_edges)
    affinities = compute_affinities(ratings, social_edges, config)
    write_parquet(affinities, processed_dir / "domain_affinities.parquet")
    worlds = build_ego_worlds(ratings, social_edges, affinities, config, fingerprint)
    write_worlds(processed_dir / "worlds.jsonl", worlds)
    splits = split_worlds(worlds, config)
    assert_no_split_leakage(splits)
    split_ids = {name: [world.world_id for world in values] for name, values in splits.items()}
    write_json(processed_dir / "world_splits.json", split_ids)

    questions = generate_questions(worlds, affinities, config)
    question_splits = {
        name: [question for question in questions if question.world_id in set(ids)]
        for name, ids in split_ids.items()
    }
    for name, values in question_splits.items():
        write_jsonl(benchmark_dir / f"{name}.jsonl", values)
    benchmark_stats = validate_questions(question_splits, worlds, ratings, affinities, config)
    results_path = project_root / str(config["outputs"]["results_dir"])
    write_json(results_path / "benchmark_statistics.json", benchmark_stats)

    stats = build_viability_stats(
        ratings,
        social_edges,
        pair_metrics,
        affinities,
        worlds,
        benchmark_stats,
        config,
        source_label,
        fingerprint,
    )
    stats["run_id"] = run_id
    metadata = {
        "run_id": run_id,
        "source": source_label,
        "created_at": datetime.now(UTC).isoformat(),
        "seed": config.get("seed", 42),
        "git_commit": _git_commit(project_root),
        "dataset_fingerprint": fingerprint,
        "python": platform.python_version(),
        "dependency_versions": _package_versions(),
        "config": config,
    }
    write_json(run_dir / "run_metadata.json", metadata)
    write_json(run_dir / "data_viability.json", stats)
    write_json(run_dir / "benchmark_statistics.json", benchmark_stats)
    report = viability_markdown(stats, run_id)
    (run_dir / "data_viability.md").write_text(report, encoding="utf-8")
    write_json(results_path / "data_viability.json", stats)
    (results_path / "data_viability.md").write_text(report, encoding="utf-8")
    return {
        "run_id": run_id,
        "stats": stats,
        "benchmark_stats": benchmark_stats,
        "run_dir": str(run_dir),
    }
