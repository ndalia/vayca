"""World-level train/dev/test splitting."""

import random
from typing import Any

from scg.schema import EgoWorld


def split_worlds(worlds: list[EgoWorld], config: dict[str, Any]) -> dict[str, list[EgoWorld]]:
    """Split by world/focal user so no person-world leaks across partitions."""

    seed = int(config.get("seed", 42))
    ratios = config.get("splits", {"train": 0.7, "dev": 0.15, "test": 0.15})
    ordered = sorted(worlds, key=lambda world: world.world_id)
    random.Random(seed).shuffle(ordered)
    count = len(ordered)
    if count >= 3:
        train_count = max(1, int(count * float(ratios["train"])))
        dev_count = max(1, int(count * float(ratios["dev"])))
        if train_count + dev_count >= count:
            train_count, dev_count = count - 2, 1
        test_count = count - train_count - dev_count
        if test_count < 1:
            raise ValueError("Unable to create non-empty train/dev/test world splits")
    else:
        train_count = count
        dev_count = 0
    return {
        "train": ordered[:train_count],
        "dev": ordered[train_count : train_count + dev_count],
        "test": ordered[train_count + dev_count :],
    }


def assert_no_split_leakage(splits: dict[str, list[EgoWorld]]) -> None:
    world_ids = [world.world_id for worlds in splits.values() for world in worlds]
    focal_ids = [world.focal_user_id for worlds in splits.values() for world in worlds]
    if len(world_ids) != len(set(world_ids)):
        raise AssertionError("world appears in multiple splits")
    if len(focal_ids) != len(set(focal_ids)):
        raise AssertionError("focal user appears in multiple splits")
