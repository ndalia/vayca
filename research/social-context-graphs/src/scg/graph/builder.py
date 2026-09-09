"""Compatibility entry point for constructing the derived graph."""

from scg.graph.affinity import compute_affinities


def build_social_context_graph(ratings, social_edges, config):
    """Return the Phase I derived SCG edge table."""

    return compute_affinities(ratings, social_edges, config)
