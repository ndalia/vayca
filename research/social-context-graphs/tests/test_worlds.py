from scg.worlds.pseudonyms import neutral_item_names, world_pseudonyms


def test_pseudonyms_are_deterministic_and_focal_is_alex():
    first = world_pseudonyms(["u3", "u1", "u2"], "u2")
    second = world_pseudonyms(["u2", "u1", "u3"], "u2")
    assert first == second
    assert first["u2"] == "Alex"
    assert set(first.values()) == {"Alex", "Maya", "Priya"}


def test_item_names_are_neutral_and_deterministic():
    items = [("i2", "books"), ("i1", "books")]
    assert neutral_item_names(items) == neutral_item_names(list(reversed(items)))
    assert all("i" not in name for name in neutral_item_names(items).values())


def test_fixture_worlds_are_bounded_and_pseudonymized(worlds):
    assert len(worlds) == 4
    for world in worlds:
        assert world.pseudonyms[world.focal_user_id] == "Alex"
        assert len(world.metadata["one_hop_people"]) >= 3
        assert len(world.metadata["two_hop_people"]) <= 5
        assert all(person_id not in world.item_names.values() for person_id in world.pseudonyms)
