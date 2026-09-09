"""YAML configuration loading with one predictable merge point."""

from pathlib import Path
from typing import Any

import yaml


def _merge(left: dict[str, Any], right: dict[str, Any]) -> dict[str, Any]:
    merged = dict(left)
    for key, value in right.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = _merge(merged[key], value)
        else:
            merged[key] = value
    return merged


def load_config(project_root: Path) -> dict[str, Any]:
    """Load the Phase I YAML files in a stable order."""

    config: dict[str, Any] = {}
    for name in (
        "data.yaml",
        "benchmark.yaml",
        "models.yaml",
        "datasets.yaml",
        "recommendation.yaml",
    ):
        path = project_root / "configs" / name
        with path.open(encoding="utf-8") as handle:
            config = _merge(config, yaml.safe_load(handle) or {})
    return config


def setting(config: dict[str, Any], *keys: str, default: Any = None) -> Any:
    value: Any = config
    for key in keys:
        if not isinstance(value, dict) or key not in value:
            return default
        value = value[key]
    return value
