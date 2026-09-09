from scg.recommendation import (
    RECOMMENDATION_METHODS,
    RecommendationEngine,
    build_candidates,
    evaluate_recommendations,
    temporal_user_splits,
)
from scg.schema import CanonicalDataset, Interaction, Item, Relationship, User


def _dataset() -> CanonicalDataset:
    items = [
        Item(item_id=f"i{index}", domain_id="books", item_type="book", categories=["books"])
        for index in range(1, 7)
    ]
    interactions = []
    for user_index, user_id in enumerate(("u1", "u2", "u3"), start=1):
        for item_index in range(1, 5):
            interactions.append(
                Interaction(
                    event_id=f"e{user_index}{item_index}",
                    user_id=user_id,
                    item_id=f"i{item_index + (user_index % 2)}",
                    rating=float(item_index),
                    timestamp=100 + item_index,
                )
            )
    return CanonicalDataset(
        dataset_id="fixture",
        users=[User(user_id=user_id) for user_id in ("u1", "u2", "u3")],
        items=items,
        interactions=interactions,
        relationships=[
            Relationship(
                relationship_id="r1",
                source_user_id="u1",
                target_user_id="u2",
                relationship_type="friend",
                directed=False,
            ),
            Relationship(
                relationship_id="r2",
                source_user_id="u1",
                target_user_id="u3",
                relationship_type="trust",
            ),
        ],
    )


def test_temporal_splits_and_candidates_hold_out_future_items():
    dataset = _dataset()
    splits = temporal_user_splits(dataset, min_interactions=3)
    assert set(splits) == {"u1", "u2", "u3"}
    for split in splits.values():
        candidates = build_candidates(dataset, split, candidate_count=4)
        assert split.test.item_id == candidates[0]
        assert split.test.item_id not in {item.item_id for item in split.train}
        assert not ({item.item_id for item in split.train} & set(candidates))
        assert split.validation is None or split.validation.item_id not in {
            item.item_id for item in split.train
        }


def test_candidate_fallback_stays_out_of_seen_items():
    dataset = _dataset()
    split = temporal_user_splits(dataset, min_interactions=3)["u1"]
    candidates = build_candidates(dataset, split, candidate_count=99)
    assert not ({item.item_id for item in split.train} & set(candidates))
    if split.validation:
        assert split.validation.item_id not in candidates


def test_uniform_negative_sampling_is_seeded_and_keeps_the_same_holdout():
    dataset = _dataset()
    split = temporal_user_splits(dataset, min_interactions=3)["u1"]
    first = build_candidates(
        dataset, split, candidate_count=4, seed=7, negative_sampling="uniform"
    )
    second = build_candidates(
        dataset, split, candidate_count=4, seed=7, negative_sampling="uniform"
    )
    assert first == second
    assert first[0] == split.test.item_id
    assert not ({item.item_id for item in split.train} & set(first))


def test_all_recommendation_conditions_share_evaluation_path():
    dataset = _dataset()
    splits = temporal_user_splits(dataset, min_interactions=3)
    engine = RecommendationEngine(dataset, splits, {"seed": 42})
    metrics, records = evaluate_recommendations(
        dataset,
        splits,
        engine,
        methods=RECOMMENDATION_METHODS,
        k_values=(1, 3),
        candidate_count=4,
        bootstrap_samples=25,
    )
    assert len(records) == len(splits) * len(RECOMMENDATION_METHODS)
    assert set(metrics["methods"]) == set(RECOMMENDATION_METHODS)
    for method in RECOMMENDATION_METHODS:
        assert "1" in metrics["methods"][method]["metrics"]
        assert "ndcg@3" in metrics["methods"][method]["metrics"]["3"]
        assert all(
            len(record.ranked_item_ids) == record.candidate_count
            for record in records
            if record.method == method
        )
    assert metrics["leakage_audit"]["status"] == "PASS"
    comparison = metrics["paired_comparisons"]["comparisons"][
        "relationship_aware_minus_popularity"
    ]
    assert comparison["metrics"]["ndcg@3"]["n"] == len(splits)
    repeated, _ = evaluate_recommendations(
        dataset,
        splits,
        engine,
        methods=RECOMMENDATION_METHODS,
        k_values=(1, 3),
        candidate_count=4,
        bootstrap_samples=25,
    )
    assert repeated["paired_comparisons"] == metrics["paired_comparisons"]
