"""Build deterministic, bounded ego worlds from normalized tables."""

import hashlib
import json
from typing import Any

import networkx as nx
import pandas as pd

from scg.config import setting
from scg.graph.affinity import canonical_pair
from scg.schema import Domain, EgoWorld, Interaction, Item, Person, SocialContextEdge
from scg.worlds.pseudonyms import neutral_item_names, world_pseudonyms


def _value(value: Any) -> Any:
    return None if pd.isna(value) else value


def _affinity_row(
    affinity_lookup: dict[tuple[str, str, str], Any], first: str, second: str, domain_id: str
) -> Any:
    source, target = canonical_pair(first, second)
    return affinity_lookup.get((source, target, domain_id))


def _graph(social_edges: pd.DataFrame) -> nx.Graph:
    graph = nx.Graph()
    for row in social_edges.itertuples(index=False):
        source, target = str(row.source_user_id), str(row.target_user_id)
        if source != target:
            graph.add_edge(source, target)
    return graph


def _edge_from_observed(row: Any) -> SocialContextEdge:
    return SocialContextEdge(
        relationship_id=str(row.relationship_id),
        source_user_id=str(row.source_user_id),
        target_user_id=str(row.target_user_id),
        relation_type=str(row.relation_type),
        valid_from=None,
        valid_to=None,
        provenance="observed",
        metadata={"time_bucket": _value(row.time_bucket)},
    )


def _edge_from_derived(row: Any) -> SocialContextEdge:
    metadata = json.loads(row.metadata) if isinstance(row.metadata, str) and row.metadata else {}
    return SocialContextEdge(
        relationship_id=str(row.relationship_id),
        source_user_id=str(row.source_user_id),
        target_user_id=str(row.target_user_id),
        relation_type=str(row.relation_type),
        domain_id=str(row.domain_id),
        weight=float(row.affinity),
        confidence=float(row.confidence),
        support_count=int(row.support_count),
        valid_from=_value(row.valid_from),
        valid_to=_value(row.valid_to),
        evidence_ids=json.loads(row.evidence_event_ids),
        provenance="derived",
        derivation_method=str(row.derivation_method),
        metadata=metadata,
    )


def build_ego_worlds(
    ratings: pd.DataFrame,
    social_edges: pd.DataFrame,
    affinities: pd.DataFrame,
    config: dict[str, Any],
    dataset_version: str = "unknown",
) -> list[EgoWorld]:
    """Construct qualifying one/two-hop worlds without using future data for selection."""

    world_config = config.get("worlds", {})
    minimum_interactions = int(world_config.get("min_user_interactions", 20))
    minimum_neighbors = int(world_config.get("min_social_neighbors", 3))
    minimum_domains = int(world_config.get("min_domains", 2))
    maximum_one_hop = int(world_config.get("max_one_hop_people", 10))
    maximum_two_hop = int(world_config.get("max_two_hop_people", 5))
    minimum_support = int(setting(config, "benchmark", "min_common_items", default=3))
    graph = _graph(social_edges)
    graph.add_nodes_from(ratings["user_id"].astype(str).unique())
    ratings_by_user = {
        str(user_id): frame for user_id, frame in ratings.groupby("user_id", sort=False)
    }
    observed_by_pair: dict[tuple[str, str], list[Any]] = {}
    for row in social_edges.itertuples(index=False):
        observed_by_pair.setdefault(
            (str(row.source_user_id), str(row.target_user_id)), []
        ).append(row)
    derived_by_pair: dict[tuple[str, str], list[Any]] = {}
    for row in affinities.itertuples(index=False):
        derived_by_pair.setdefault(
            (str(row.source_user_id), str(row.target_user_id)), []
        ).append(row)
    affinity_lookup = {
        (str(row.source_user_id), str(row.target_user_id), str(row.domain_id)): row
        for row in affinities.itertuples(index=False)
    }
    worlds: list[EgoWorld] = []

    for focal_user_id in sorted(str(value) for value in ratings["user_id"].unique()):
        focal_ratings = ratings_by_user[focal_user_id]
        if len(focal_ratings) < minimum_interactions:
            continue
        neighbors = sorted(str(value) for value in graph.neighbors(focal_user_id))
        if len(neighbors) < minimum_neighbors:
            continue
        focal_domains = sorted(str(value) for value in focal_ratings["domain_id"].unique())
        useful_domains = [
            domain_id
            for domain_id in focal_domains
            if any(
                (row is not None and int(row.support_count) >= minimum_support)
                for neighbor in neighbors
                for row in [_affinity_row(affinity_lookup, focal_user_id, neighbor, domain_id)]
            )
        ]
        if len(useful_domains) < minimum_domains:
            continue

        def neighbor_key(person_id: str) -> tuple[float, int, str]:
            rows = [
                _affinity_row(affinity_lookup, focal_user_id, person_id, domain_id)
                for domain_id in useful_domains
            ]
            rows = [row for row in rows if row is not None]
            best = max((float(row.affinity) for row in rows), default=-1.0)
            support = max((int(row.support_count) for row in rows), default=0)
            return (-best, -support, person_id)

        one_hop = sorted(neighbors, key=neighbor_key)[:maximum_one_hop]
        two_hop_candidates = {
            candidate
            for person_id in one_hop
            for candidate in graph.neighbors(person_id)
            if candidate != focal_user_id and candidate not in one_hop
        }
        two_hop = sorted(two_hop_candidates, key=lambda person: (-graph.degree(person), person))[
            :maximum_two_hop
        ]
        selected = sorted({focal_user_id, *one_hop, *two_hop})
        world_ratings = pd.concat(
            [ratings_by_user[user_id] for user_id in selected if user_id in ratings_by_user],
            ignore_index=True,
        )
        world_ratings = world_ratings[world_ratings["domain_id"].isin(useful_domains)].copy()
        world_interactions = [
            Interaction(
                event_id=str(row.event_id),
                user_id=str(row.user_id),
                item_id=str(row.item_id),
                domain_id=str(row.domain_id),
                rating=float(row.rating),
                helpfulness=_value(row.helpfulness),
                timestamp=_value(row.timestamp),
            )
            for row in world_ratings.itertuples(index=False)
        ]
        world_items = sorted({(item.item_id, item.domain_id) for item in world_interactions})
        timestamps = [item.timestamp for item in world_interactions if item.timestamp is not None]
        relationships = [
            _edge_from_observed(row)
            for source_user_id in selected
            for target_user_id in selected
            for row in observed_by_pair.get((source_user_id, target_user_id), [])
        ]
        relationships.extend(
            _edge_from_derived(row)
            for source_user_id in selected
            for target_user_id in selected
            for row in derived_by_pair.get((source_user_id, target_user_id), [])
        )
        relationships.sort(key=lambda edge: edge.relationship_id)
        pseudonyms = world_pseudonyms(selected, focal_user_id)
        world_id = (
            f"world_{hashlib.sha1(f'{dataset_version}|{focal_user_id}'.encode()).hexdigest()[:12]}"
        )
        worlds.append(
            EgoWorld(
                world_id=world_id,
                focal_user_id=focal_user_id,
                people=[Person(person_id=person_id) for person_id in selected],
                relationships=relationships,
                items=[
                    Item(item_id=item_id, domain_id=domain_id) for item_id, domain_id in world_items
                ],
                interactions=world_interactions,
                domains=[
                    Domain(domain_id=domain_id, label=domain_id) for domain_id in useful_domains
                ],
                time_range=(
                    min(timestamps) if timestamps else None,
                    max(timestamps) if timestamps else None,
                ),
                pseudonyms=pseudonyms,
                item_names=neutral_item_names(world_items),
                metadata={
                    "dataset_version": dataset_version,
                    "one_hop_people": one_hop,
                    "two_hop_people": two_hop,
                    "useful_domains": useful_domains,
                    "seed": setting(config, "seed", default=42),
                },
            )
        )
    return worlds
