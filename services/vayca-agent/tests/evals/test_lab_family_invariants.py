"""Independent arithmetic checks: do not reuse the generator's feasibility oracle."""

from datetime import timedelta

import pytest

from vayca_agent.lab.models import GeneratedCaseConfig
from vayca_agent.lab.scenario import generate_cases


@pytest.mark.parametrize("family", ["delayed_arrival_family_v1", "cascading_disruption_family_v1"])
@pytest.mark.parametrize("seed", [1, 7, 19, 42, 99])
def test_generated_original_itinerary_is_sequentially_reachable(family, seed):
    config = GeneratedCaseConfig(family_id=family, seed=seed, count=3)
    bundles = generate_cases(config)
    assert len(bundles) == 3
    assert [b.scenario.model_dump() for b in bundles] == [
        b.scenario.model_dump() for b in generate_cases(config)
    ]
    for bundle in bundles:
        scenario = bundle.scenario
        trip = scenario.trip
        assert scenario.family_id == family
        items = sorted(trip.items, key=lambda item: item.start_at)
        assert items[0].kind == "arrival"
        assert items[0].start_at == trip.original_arrival_at
        for before, after in zip(items, items[1:]):
            routes = [
                route
                for route in trip.routes
                if route.origin_id in {before.id, before.location_id}
                and route.destination_id in {after.id, after.location_id}
            ]
            assert len(routes) == 1, f"missing or ambiguous route: {before.id} -> {after.id}"
            route = routes[0]
            assert (
                before.end_at
                + timedelta(minutes=route.travel_minutes + route.required_buffer_minutes)
                <= after.start_at
            ), f"impossible original transfer: {before.id} -> {after.id}"
        assert not set(trip.authorized_actions) & set(trip.forbidden_actions)
        assert trip.current_arrival_at > trip.original_arrival_at
        assert bundle.expectations.family_id == family
        assert trip.protected_item_ids
