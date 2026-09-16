import hashlib
from pathlib import Path

import pytest

from vayca_agent.lab.models import GeneratedCaseConfig
from vayca_agent.lab.scenario import (
    FIXTURE_DIR,
    generate_cases,
    list_simulation_presets,
    load_reference_bundle,
    simulation_config,
    validate_scenario,
)

PRESET_IDS = ("baseline", "tight_connections", "no_replacement", "varied_transfers")


def _combination(bundle):
    trip = bundle.scenario.trip
    route = next(route for route in trip.routes if route.destination_id == "activity-timed-001")
    availability = next(fact for fact in trip.availability if fact.activity_id == "cafe-001")
    return (
        trip.current_arrival_at,
        route.travel_minutes,
        route.required_buffer_minutes,
        availability.available,
    )


def test_catalog_has_operator_metadata_and_case_cap():
    presets = list_simulation_presets()

    assert [preset["id"] for preset in presets] == list(PRESET_IDS)
    assert all(
        {"id", "title", "description", "coverage", "limits"} <= preset.keys() for preset in presets
    )
    assert all(preset["limits"]["max_count"] == 10 for preset in presets)


def test_simulation_config_resolves_existing_and_richer_configs():
    assert simulation_config("baseline", 7, 3) == GeneratedCaseConfig(seed=7, count=3)
    assert simulation_config("tight_connections", 7, 3).transfer_minutes == (35, 40, 50, 60)
    assert simulation_config("no_replacement", 7, 3).alternative_available is False
    assert len(simulation_config("varied_transfers", 7, 3).transfer_minutes) > 1


@pytest.mark.parametrize("preset_id", PRESET_IDS)
def test_preset_generation_is_deterministic_and_independently_validated(preset_id):
    config = simulation_config(preset_id, seed=417, count=10)
    first = generate_cases(config)
    second = generate_cases(config)

    assert [bundle.scenario.model_dump(mode="json") for bundle in first] == [
        bundle.scenario.model_dump(mode="json") for bundle in second
    ]
    assert all(validate_scenario(bundle.scenario, bundle.expectations) for bundle in first)


def test_preset_category_coverage():
    expected = {
        "baseline": {"original_feasible", "repair_available", "no_replacement"},
        "tight_connections": {"original_feasible", "repair_available", "no_replacement"},
        "no_replacement": {"original_feasible", "no_replacement"},
        "varied_transfers": {"original_feasible", "repair_available", "no_replacement"},
    }

    for preset_id, categories in expected.items():
        bundles = generate_cases(simulation_config(preset_id, seed=29, count=10))
        assert {bundle.expectations.expected_category for bundle in bundles} == categories


@pytest.mark.parametrize("preset_id", PRESET_IDS)
def test_presets_remain_valid_across_seed_variations(preset_id):
    for seed in range(50):
        bundles = generate_cases(simulation_config(preset_id, seed=seed, count=10))
        assert len(bundles) == 10
        for bundle in bundles:
            assert validate_scenario(bundle.scenario, bundle.expectations).original_feasible


def test_richer_presets_use_distinct_actual_facts_when_available():
    for preset_id in ("tight_connections", "no_replacement", "varied_transfers"):
        bundles = generate_cases(simulation_config(preset_id, seed=91, count=10))
        assert len({_combination(bundle) for bundle in bundles}) == len(bundles)

    varied = generate_cases(simulation_config("varied_transfers", seed=91, count=10))
    assert len({bundle.scenario.trip.routes[0].travel_minutes for bundle in varied}) > 1


def test_invalid_preset_is_not_silently_repaired():
    with pytest.raises(ValueError, match="unknown simulation preset"):
        simulation_config("not-a-preset", seed=1, count=3)


def test_preset_count_cap_uses_existing_config_validation():
    with pytest.raises(ValueError, match="less than or equal to 10"):
        simulation_config("baseline", seed=1, count=11)


def test_reference_fixture_is_unchanged_and_still_valid():
    reference = load_reference_bundle()
    scenario_path = Path(FIXTURE_DIR) / "delayed_arrival_001.json"
    expectations_path = Path(FIXTURE_DIR) / "delayed_arrival_001.expectations.json"

    assert reference.scenario.case_id == "delayed_arrival_001"
    assert reference.expectations.case_id == "delayed_arrival_001"
    assert hashlib.sha256(scenario_path.read_bytes()).hexdigest() == (
        "ec8f2d20877eafad3d60ff20a5f51b330eedfee2af8dc08db81b2ffad444f4a3"
    )
    assert hashlib.sha256(expectations_path.read_bytes()).hexdigest() == (
        "39716b8b05855e2f0ea4f6927e7e22d882c355282999dc5c26c74b3f8b2b28b9"
    )
