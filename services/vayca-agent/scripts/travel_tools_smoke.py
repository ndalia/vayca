"""Real stdio MCP smoke with explicit fixture providers and no network travel calls."""

import asyncio
import json
import sys
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from vayca_agent.domain.providers import WeatherForecast
from vayca_agent.providers.fake import FakeMapsProvider, FakeWeatherProvider
from vayca_agent.recommendation.models import Place
from vayca_agent.recommendation.providers import StaticPlaceProvider
from vayca_agent.recommendation.route import MapsRoutingAdapter, RouteEstimate
from vayca_agent.travel_tools import TravelTools, create_mcp_server


def fixture_tools():
    place = Place(
        id="fixture:ramen",
        entity_type="restaurant",
        provider="fixture",
        name="Fixture Ramen",
        cuisines=["ramen"],
    )
    return TravelTools(
        user_id=UUID(int=1),
        places=StaticPlaceProvider([place]),
        routes=MapsRoutingAdapter(FakeMapsProvider()),
        weather=FakeWeatherProvider(),
    )


async def smoke():
    parameters = StdioServerParameters(
        command=sys.executable, args=[str(Path(__file__).resolve()), "--server"]
    )
    async with stdio_client(parameters) as (reader, writer):
        async with ClientSession(reader, writer) as session:
            await asyncio.wait_for(session.initialize(), 10)
            listed = await asyncio.wait_for(session.list_tools(), 10)
            names = {tool.name for tool in listed.tools}
            assert names == {
                "search_places",
                "get_place_details",
                "get_opening_hours",
                "get_route",
                "estimate_travel_time",
                "get_weather",
            }
            assert all(tool.outputSchema for tool in listed.tools)
            search = await session.call_tool(
                "search_places", {"request": {"entity_type": "restaurant", "query": "ramen"}}
            )
            assert not search.isError
            place = Place.model_validate(search.structuredContent["result"][0])
            details = await session.call_tool(
                "get_place_details", {"place": place.model_dump(mode="json")}
            )
            assert not details.isError
            assert Place.model_validate(details.structuredContent).id == place.id
            hours = await session.call_tool(
                "get_opening_hours", {"place": place.model_dump(mode="json")}
            )
            assert not hours.isError
            assert hours.structuredContent["regular_hours"] == {}
            route = await session.call_tool("get_route", {"origin": "A", "destination": "B"})
            assert not route.isError
            assert RouteEstimate.model_validate(route.structuredContent).verified is False
            estimate = await session.call_tool(
                "estimate_travel_time", {"origin": "A", "destination": "B", "mode": "transit"}
            )
            assert not estimate.isError
            assert RouteEstimate.model_validate(estimate.structuredContent).travel_mode == "transit"
            weather = await session.call_tool(
                "get_weather",
                {"latitude": 48.85, "longitude": 2.35, "at": datetime.now(UTC).isoformat()},
            )
            assert not weather.isError
            assert WeatherForecast.model_validate(weather.structuredContent).source == "fake"
            denied = await session.call_tool(
                "search_places",
                {
                    "request": {
                        "user_id": str(UUID(int=2)),
                        "entity_type": "restaurant",
                        "query": "ramen",
                    }
                },
            )
            assert denied.isError
            print(
                json.dumps(
                    {
                        "status": "PASS",
                        "transport": "stdio MCP",
                        "mode": "fixture",
                        "tools": sorted(names),
                        "network_travel_calls": 0,
                    }
                )
            )


if __name__ == "__main__":
    if "--server" in sys.argv:
        create_mcp_server(fixture_tools()).run(transport="stdio")
    else:
        asyncio.run(asyncio.wait_for(smoke(), 30))
