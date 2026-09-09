from scg.worlds.split import assert_no_split_leakage, split_worlds


def test_world_split_is_deterministic_and_disjoint(worlds, config):
    first = split_worlds(worlds, config)
    second = split_worlds(worlds, config)
    assert {name: [world.world_id for world in values] for name, values in first.items()} == {
        name: [world.world_id for world in values] for name, values in second.items()
    }
    assert_no_split_leakage(first)
    assert {name: len(values) for name, values in first.items()} == {
        "train": 2,
        "dev": 1,
        "test": 1,
    }
