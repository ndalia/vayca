from pathlib import Path

import pytest

from scg.config import load_config
from scg.data.preprocess import load_and_normalize
from scg.graph.affinity import compute_affinities
from scg.worlds.builder import build_ego_worlds

PROJECT_ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def config() -> dict:
    return load_config(PROJECT_ROOT)


@pytest.fixture
def normalized(config: dict):
    return load_and_normalize(PROJECT_ROOT / "data/raw/synthetic", config)


@pytest.fixture
def graph_data(config: dict, normalized):
    ratings, social, domains = normalized
    affinities = compute_affinities(ratings, social, config)
    return ratings, social, domains, affinities


@pytest.fixture
def worlds(config: dict, graph_data):
    ratings, social, _, affinities = graph_data
    return build_ego_worlds(ratings, social, affinities, config, "fixture")
