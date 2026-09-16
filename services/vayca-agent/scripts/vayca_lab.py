#!/usr/bin/env python3
"""Run the bounded VAYCA Lab experiment and synthetic batch."""

from __future__ import annotations

import argparse
import asyncio
from pathlib import Path

from vayca_agent.lab.models import GeneratedCaseConfig
from vayca_agent.lab.runner import run_batch, run_case, write_generated_batch
from vayca_agent.lab.scenario import (
    FIXTURE_DIR,
    FixtureValidationError,
    load_expectations,
    load_scenario,
)


def _int_values(value: str) -> tuple[int, ...]:
    try:
        values = tuple(int(item.strip()) for item in value.split(",") if item.strip())
    except ValueError as exc:
        raise argparse.ArgumentTypeError("expected comma-separated integers") from exc
    if not values:
        raise argparse.ArgumentTypeError("at least one integer is required")
    return values


def _config(args: argparse.Namespace) -> GeneratedCaseConfig:
    return GeneratedCaseConfig(
        family_id=args.family,
        seed=args.seed,
        count=args.count,
        arrival_delay_minutes=args.arrival_delays,
        transfer_minutes=args.transfers,
        required_buffer_minutes=args.buffers,
        alternative_available=args.alternative_available,
    )


def _add_generation_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--family", default="delayed_arrival_family_v1")
    parser.add_argument("--seed", type=int, required=True)
    parser.add_argument("--count", type=int, default=3)
    parser.add_argument("--arrival-delays", type=_int_values, default=(20, 40, 60))
    parser.add_argument("--transfers", type=_int_values, default=(40,))
    parser.add_argument("--buffers", type=_int_values, default=(10,))
    parser.add_argument(
        "--alternative-available",
        dest="alternative_available",
        action="store_true",
        default=None,
        help="force the optional alternative to be available",
    )
    parser.add_argument(
        "--no-alternative-available",
        dest="alternative_available",
        action="store_false",
        help="force the optional alternative to be unavailable",
    )
    parser.add_argument("--out", type=Path, required=True)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="VAYCA Lab controlled replanning experiment")
    commands = parser.add_subparsers(dest="command", required=True)

    run = commands.add_parser("run", help="run one hand-authored or supplied fixture")
    run.add_argument("--fixture", type=Path, default=FIXTURE_DIR / "delayed_arrival_001.json")
    run.add_argument(
        "--expectations", type=Path, default=FIXTURE_DIR / "delayed_arrival_001.expectations.json"
    )
    run.add_argument("--mode", choices=("offline", "scripted", "real"), default="offline")
    run.add_argument("--model", help="explicit provider:model for --mode real")
    run.add_argument("--out", type=Path)
    run.add_argument("--wall-clock-seconds", type=float, default=60.0)

    generate = commands.add_parser("generate", help="generate and save validated fixtures")
    _add_generation_args(generate)

    batch = commands.add_parser("batch", help="generate and run a bounded batch")
    _add_generation_args(batch)
    batch.add_argument("--mode", choices=("offline", "real"), default="offline")
    batch.add_argument("--model", help="explicit provider:model for --mode real")
    batch.add_argument("--wall-clock-seconds", type=float, default=60.0)

    show = commands.add_parser("show", help="print a saved report")
    show.add_argument("path", type=Path)
    return parser


async def _run(args: argparse.Namespace) -> int:
    if args.command == "run":
        scenario = load_scenario(args.fixture)
        expectations = load_expectations(args.expectations) if args.expectations else None
        result = await run_case(
            scenario,
            expectations=expectations,
            mode=args.mode,
            model=args.model,
            output_dir=args.out,
            wall_clock_seconds=args.wall_clock_seconds,
        )
        print(result.output_dir)
        return 0 if result.record.status == "completed" else 2
    if args.command == "generate":
        output_dir = args.out
        manifest = write_generated_batch(_config(args), output_dir)
        print(output_dir / "manifest.json")
        print(f"generated {len(manifest['cases'])} cases")
        return 0
    if args.command == "batch":
        result = await run_batch(
            _config(args),
            mode=args.mode,
            model=args.model,
            output_dir=args.out,
            wall_clock_seconds=args.wall_clock_seconds,
        )
        print(result.output_dir / "report.md")
        print(result.summary)
        return (
            0
            if result.summary["counts"]["failed"] == 0 and result.summary["counts"]["skipped"] == 0
            else 2
        )
    if args.command == "show":
        print(args.path.read_text(encoding="utf-8"), end="")
        return 0
    raise AssertionError(f"unknown command: {args.command}")


def main() -> int:
    args = _build_parser().parse_args()
    try:
        return asyncio.run(_run(args))
    except FixtureValidationError as exc:
        print(f"invalid fixture or generation configuration: {exc}")
        return 2
    except ValueError as exc:
        print(f"invalid lab configuration: {exc}")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
