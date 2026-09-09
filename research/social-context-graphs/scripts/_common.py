"""Shared path and table helpers for the small researcher-facing scripts."""

import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "src"))


def project_path(value: str | None, default: str) -> Path:
    return PROJECT_ROOT / (value or default)
