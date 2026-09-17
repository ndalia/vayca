from datetime import UTC, datetime
from uuid import UUID

import pytest

from vayca_agent.providers.fake import FakeMapsProvider, FakeWeatherProvider
from vayca_agent.recommendation.models import Place, RecommendationRequest
from vayca_agent.recommendation.providers import StaticPlaceProvider
from vayca_agent.recommendation.route import MapsRoutingAdapter
from vayca_agent.travel_tools import TravelTools, create_mcp_server


def tools(**kwargs):
    return TravelTools(
        user_id=UUID(int=1),
        places=StaticPlaceProvider(
            [Place(id="fixture", entity_type="restaurant", provider="fixture", name="Fixture")]
        ),
        routes=MapsRoutingAdapter(FakeMapsProvider()),
        weather=FakeWeatherProvider(),
        **kwargs,
    )


@pytest.mark.asyncio
async def test_canonical_tools_validate_principal_budget_and_unknown_evidence():
    travel = tools(max_calls=3)
    with pytest.raises(ValueError, match="principal"):
        await travel.search_places(
            RecommendationRequest(user_id=UUID(int=2), entity_type="restaurant", query="food")
        )
    place = (
        await travel.search_places(RecommendationRequest(entity_type="restaurant", query="food"))
    )[0]
    assert not (await travel.get_opening_hours(place)).known
    route = await travel.get_route("A", "B", "transit")
    assert route.verified is False
    with pytest.raises(ValueError, match="budget"):
        await travel.get_weather(0, 0, datetime.now(UTC))
    with pytest.raises(ValueError):
        await tools().get_weather(91, 0, datetime.now(UTC))
    with pytest.raises(ValueError):
        await tools().get_weather(0, 0, datetime(2030, 1, 1))
    with pytest.raises(ValueError):
        await tools().get_route("A", "B", "teleport")


@pytest.mark.asyncio
async def test_mcp_schema_is_typed_and_read_only():
    registered = await create_mcp_server(tools()).list_tools()
    assert len(registered) == 6
    assert all(tool.outputSchema and tool.annotations.readOnlyHint for tool in registered)


@pytest.mark.asyncio
async def test_google_metadata_hours_are_preserved():
    place = Place(
        id="hours",
        entity_type="restaurant",
        provider="google",
        name="Hours",
        metadata={
            "timezone": "Asia/Tokyo",
            "regular_opening_hours": {
                "periods": [{"open": {"day": 1, "hour": 9}, "close": {"day": 1, "hour": 22}}]
            },
        },
    )
    travel = tools()
    travel.places = StaticPlaceProvider([place])
    hours = await travel.get_opening_hours(place)
    assert hours.known
    assert hours.timezone == "Asia/Tokyo"
