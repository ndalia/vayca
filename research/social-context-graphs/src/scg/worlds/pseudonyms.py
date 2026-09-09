"""World-local names that keep raw identifiers out of model prompts."""

import hashlib

PERSON_NAMES = [
    "Alex",
    "Maya",
    "Priya",
    "Daniel",
    "Jordan",
    "Sam",
    "Leah",
    "Noah",
    "Ari",
    "Riley",
    "Taylor",
    "Morgan",
]
CODE_WORDS = [
    "Cedar",
    "Juniper",
    "Maple",
    "Orion",
    "Quartz",
    "River",
    "Sage",
    "Willow",
    "Aspen",
    "Harbor",
    "Lumen",
    "North",
]


def world_pseudonyms(person_ids: list[str], focal_user_id: str) -> dict[str, str]:
    """Assign deterministic names, always reserving Alex for the focal person."""

    ordered = sorted(set(person_ids))
    if focal_user_id not in ordered:
        raise ValueError("focal_user_id must be included in person_ids")
    remaining = [person_id for person_id in ordered if person_id != focal_user_id]
    names = {focal_user_id: PERSON_NAMES[0]}
    for index, person_id in enumerate(remaining, start=1):
        names[person_id] = (
            PERSON_NAMES[index] if index < len(PERSON_NAMES) else f"Person {index + 1}"
        )
    return names


def neutral_item_names(items: list[tuple[str, str]]) -> dict[str, str]:
    """Create neutral, non-sentiment-bearing labels for local-world items."""

    labels: dict[str, str] = {}
    used: dict[str, int] = {}
    for item_id, domain_id in sorted(items):
        domain_label = str(domain_id).replace("_", " ").title()
        index = int(hashlib.sha1(str(item_id).encode()).hexdigest()[:8], 16) % len(CODE_WORDS)
        code = CODE_WORDS[index]
        key = f"{domain_label} {code}"
        used[key] = used.get(key, 0) + 1
        labels[item_id] = key if used[key] == 1 else f"{key} {used[key]}"
    return labels
