"""Dataset-independent adapters and canonical records."""

from scg.datasets.base import (
    DatasetAdapter,
    canonical_fingerprint,
    canonical_to_frames,
    dataset_statistics,
)
from scg.datasets.douban import DoubanAdapter
from scg.datasets.epinions import EpinionsAdapter
from scg.datasets.registry import build_adapter
from scg.datasets.yelp import YelpAdapter

__all__ = [
    "DatasetAdapter",
    "DoubanAdapter",
    "EpinionsAdapter",
    "YelpAdapter",
    "build_adapter",
    "canonical_fingerprint",
    "canonical_to_frames",
    "dataset_statistics",
]
