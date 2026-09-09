from scg.io import read_worlds, write_worlds


def test_world_jsonl_round_trip(tmp_path, worlds):
    path = tmp_path / "worlds.jsonl"
    write_worlds(path, worlds)
    loaded = read_worlds(path)
    assert [world.model_dump() for world in loaded] == [world.model_dump() for world in worlds]
