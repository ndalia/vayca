from pathlib import Path

from scg.data.epinions import EpinionsDataset


def test_headered_ratings_and_optional_domain_file_are_parsed(tmp_path: Path):
    (tmp_path / "ratings.csv").write_text(
        "user_id,item_id,rating,helpfulness,timestamp\nu1,i1,4,0.8,123\n", encoding="utf-8"
    )
    (tmp_path / "trust.csv").write_text("source_user_id,target_user_id\nu1,u2\n", encoding="utf-8")
    (tmp_path / "item_domains.csv").write_text("item_id,domain_id\ni1,books\n", encoding="utf-8")
    config = {
        "dataset": {
            "ratings_file": "ratings.csv",
            "relationships_file": "trust.csv",
            "domains_file": "item_domains.csv",
        }
    }
    dataset = EpinionsDataset(tmp_path, config)
    ratings = dataset.load_interactions()
    assert ratings.iloc[0].to_dict() == {
        "user_id": "u1",
        "item_id": "i1",
        "domain_id": "",
        "rating": 4.0,
        "helpfulness": 0.8,
        "timestamp": 123,
    }
    assert dataset.load_relationships().iloc[0].source_user_id == "u1"
    assert dataset.load_domains().iloc[0].domain_id == "books"


def test_positional_four_column_file_uses_timestamp(tmp_path: Path):
    (tmp_path / "ratings.csv").write_text("u1 i1 4 123\n", encoding="utf-8")
    (tmp_path / "trust.csv").write_text("u1 u2\n", encoding="utf-8")
    dataset = EpinionsDataset(
        tmp_path,
        {
            "dataset": {
                "ratings_file": "ratings.csv",
                "relationships_file": "trust.csv",
                "fourth_column": "timestamp",
            }
        },
    )
    assert dataset.load_interactions().iloc[0].timestamp == 123


def test_epinions_six_column_export_preserves_category_and_timestamp(tmp_path: Path):
    (tmp_path / "ratings.csv").write_text(
        "1.0000000e+000 2.0000000e+000 4.0000000e+000 5 2 9.7323480e+008\n",
        encoding="utf-8",
    )
    (tmp_path / "trust.csv").write_text("1 2\n", encoding="utf-8")
    dataset = EpinionsDataset(
        tmp_path,
        {"dataset": {"ratings_file": "ratings.csv", "relationships_file": "trust.csv"}},
    )
    assert dataset.load_interactions().iloc[0].to_dict() == {
        "user_id": "1",
        "item_id": "2",
        "domain_id": "4",
        "rating": 5.0,
        "helpfulness": 2.0,
        "timestamp": 973234800,
    }
