import math

import numpy as np

from scg.graph.affinity import (
    confidence,
    cosine_similarity,
    mean_absolute_rating_difference,
    pearson_similarity,
)


def test_affinity_metrics_and_confidence_are_distinct():
    left = np.array([1.0, 2.0, 3.0])
    right = np.array([1.0, 2.0, 3.0])
    assert pearson_similarity(left, right) == 1.0
    assert cosine_similarity(left, right) == 1.0
    assert mean_absolute_rating_difference(left, right) == 1.0
    assert math.isclose(confidence(3, 5), 1 - math.exp(-3 / 5))
    assert confidence(3, 5) < 1.0


def test_constant_vectors_do_not_emit_nan():
    assert pearson_similarity(np.array([4.0, 4.0]), np.array([1.0, 2.0])) == 0.0


def test_fixture_has_shrunk_domain_edges(graph_data):
    _, _, _, affinities = graph_data
    row = affinities[
        (affinities.source_user_id == "u1")
        & (affinities.target_user_id == "u2")
        & (affinities.domain_id == "restaurants")
    ].iloc[0]
    assert row.support_count == 8
    assert math.isclose(row.affinity, 8 / 13)
    assert 0 < row.confidence < 1
