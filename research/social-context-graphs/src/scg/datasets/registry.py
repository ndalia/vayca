"""Dataset adapter registry."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from scg.datasets.douban import DoubanAdapter
from scg.datasets.epinions import EpinionsAdapter
from scg.datasets.yelp import YelpAdapter


def build_adapter(name: str, root: Path, config: dict[str, Any]):
    adapters = {
        "epinions": EpinionsAdapter,
        "yelp": YelpAdapter,
        "douban": DoubanAdapter,
    }
    try:
        adapter = adapters[name.lower()]
    except KeyError as error:
        raise ValueError(f"Unsupported dataset: {name}") from error
    return adapter(root, config)
