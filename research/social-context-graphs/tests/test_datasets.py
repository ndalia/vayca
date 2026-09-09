import json
from pathlib import Path

from scg.datasets import DoubanAdapter, EpinionsAdapter, YelpAdapter, canonical_to_frames


def _write_jsonl(path: Path, records: list[dict]):
    path.write_text("\n".join(json.dumps(record) for record in records) + "\n", encoding="utf-8")


def test_yelp_adapter_maps_reviews_categories_and_undirected_friends(tmp_path: Path):
    _write_jsonl(
        tmp_path / "users.json",
        [{"user_id": "u1", "name": "A", "friends": "u2", "average_stars": 4.5}],
    )
    _write_jsonl(
        tmp_path / "businesses.json",
        [{"business_id": "b1", "name": "Cafe", "categories": "Restaurants, Coffee"}],
    )
    _write_jsonl(
        tmp_path / "reviews.json",
        [
            {
                "user_id": "u1",
                "business_id": "b1",
                "stars": 5,
                "date": "2020-01-02 00:00:00",
                "text": "quiet cafe",
                "useful": 2,
            }
        ],
    )
    dataset = YelpAdapter(
        tmp_path,
        {
            "datasets": {
                "yelp": {
                    "users_file": "users.json",
                    "items_file": "businesses.json",
                    "interactions_file": "reviews.json",
                }
            }
        },
    ).load()
    assert dataset.dataset_id == "yelp"
    assert dataset.items[0].categories == ["restaurants", "coffee"]
    assert dataset.interactions[0].interaction_type == "review"
    assert dataset.interactions[0].review_text == "quiet cafe"
    assert dataset.relationships[0].relationship_type == "friend"
    assert dataset.relationships[0].directed is False
    assert canonical_to_frames(dataset)[0].iloc[0].item_id == "b1"


def test_douban_adapter_preserves_item_domains_and_directed_social_edges(tmp_path: Path):
    (tmp_path / "user_movie.dat").write_text("u1 m1 5 1700000000\n", encoding="utf-8")
    (tmp_path / "user_book.dat").write_text("u1 b1 4 1700000100\n", encoding="utf-8")
    (tmp_path / "user_friend.dat").write_text("u1 u2\n", encoding="utf-8")
    dataset = DoubanAdapter(
        tmp_path,
        {
            "datasets": {
                "douban": {
                    "interactions_files": ["user_movie.dat", "user_book.dat"],
                    "relationships_file": "user_friend.dat",
                }
            }
        },
    ).load()
    assert {item.domain_id for item in dataset.items} == {"movies", "books"}
    assert {interaction.domain_id for interaction in dataset.interactions} == {"movies", "books"}
    assert dataset.relationships[0].relationship_type == "friend"
    assert dataset.relationships[0].directed is True


def test_epinions_adapter_maps_trust_to_canonical_relationship(tmp_path: Path):
    (tmp_path / "ratings.csv").write_text(
        "u1 i1 4 1700000000\nu2 i1 5 1700000001\n", encoding="utf-8"
    )
    (tmp_path / "trust.csv").write_text("u1 u2\n", encoding="utf-8")
    (tmp_path / "item_domains.csv").write_text("i1 books\n", encoding="utf-8")
    dataset = EpinionsAdapter(
        tmp_path,
        {
            "dataset": {
                "ratings_file": "ratings.csv",
                "relationships_file": "trust.csv",
                "domains_file": "item_domains.csv",
            }
        },
    ).load()
    assert dataset.interactions[0].interaction_type == "rating"
    assert dataset.interactions[0].domain_id == "books"
    assert dataset.relationships[0].relationship_type == "explicit_trust"
    assert dataset.relationships[0].directed is True
