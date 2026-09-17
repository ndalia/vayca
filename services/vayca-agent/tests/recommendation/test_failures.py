import httpx
import pytest

from vayca_agent.recommendation import (
    FailureAttributionError,
    FailureCategory,
    GooglePlacesProvider,
    RecommendationRequest,
    TripContext,
    traveler_message,
)


def _locality_response(name="Philadelphia"):
    return {
        "places": [
            {
                "displayName": {"text": name},
                "formattedAddress": f"{name}, United States",
                "types": ["locality"],
                "location": {"latitude": 39.95, "longitude": -75.16},
                "viewport": {
                    "low": {"latitude": 39.8, "longitude": -75.3},
                    "high": {"latitude": 40.1, "longitude": -75.0},
                },
            }
        ]
    }


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status", "category", "code", "message"),
    [
        (
            401,
            FailureCategory.AUTHENTICATION,
            "provider_authentication",
            "Place search isn’t configured correctly right now. No plans were added.",
        ),
        (
            403,
            FailureCategory.AUTHORIZATION,
            "provider_authorization",
            "Place search isn’t configured correctly right now. No plans were added.",
        ),
        (
            429,
            FailureCategory.RATE_LIMITED,
            "provider_rate_limited",
            "Place search is temporarily unavailable. Try again shortly.",
        ),
        (
            408,
            FailureCategory.TIMEOUT,
            "provider_timeout",
            "Place search is temporarily unavailable. Try again shortly.",
        ),
        (
            500,
            FailureCategory.PROVIDER_UNAVAILABLE,
            "provider_unavailable",
            "Place search is temporarily unavailable. Try again shortly.",
        ),
    ],
)
async def test_google_failure_statuses_are_attributed(status, category, code, message):
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda request: httpx.Response(status))
    ) as client:
        provider = GooglePlacesProvider("test-key", client=client)
        with pytest.raises(Exception):
            await provider.search(
                RecommendationRequest(
                    query="coffee",
                    entity_type="restaurant",
                    context=TripContext(destination="Philadelphia"),
                ),
                limit=3,
            )

    observation = provider.last_failure_observations[0]
    assert (observation.category, observation.code) == (category, code)
    assert traveler_message(observation) == message


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "error",
    [
        httpx.ReadTimeout("timeout"),
        httpx.ConnectError("network"),
    ],
)
async def test_google_timeout_and_network_failures_are_distinct(error):
    def handler(request):
        raise error

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        provider = GooglePlacesProvider("test-key", client=client)
        with pytest.raises(Exception):
            await provider.search(
                RecommendationRequest(
                    query="coffee",
                    entity_type="restaurant",
                    context=TripContext(destination="Philadelphia"),
                ),
                limit=3,
            )

    observation = provider.last_failure_observations[0]
    expected = (
        FailureCategory.TIMEOUT
        if isinstance(error, httpx.TimeoutException)
        else FailureCategory.NETWORK
    )
    assert observation.category is expected
    assert observation.code in {"provider_timeout", "provider_network"}


@pytest.mark.asyncio
async def test_malformed_success_is_provider_contract_failure():
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda request: httpx.Response(200, json={"places": {}}))
    ) as client:
        provider = GooglePlacesProvider("test-key", client=client)
        with pytest.raises(Exception):
            await provider.search(
                RecommendationRequest(
                    query="coffee",
                    entity_type="restaurant",
                    context=TripContext(destination="Philadelphia"),
                ),
                limit=3,
            )

    observation = provider.last_failure_observations[0]
    assert observation.category is FailureCategory.PROVIDER_CONTRACT
    assert observation.code == "provider_contract"
    assert traveler_message(observation) == (
        "I couldn’t use the place-search result. No plans were added."
    )


@pytest.mark.asyncio
async def test_airport_only_phl_lookup_is_destination_unverified_not_google_unavailable():
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda request: httpx.Response(
                200,
                json={
                    "places": [
                        {
                            "displayName": {"text": "Philadelphia International Airport"},
                            "formattedAddress": "Philadelphia, PA",
                            "types": ["airport"],
                            "location": {"latitude": 39.87, "longitude": -75.24},
                            "viewport": {
                                "low": {"latitude": 39.8, "longitude": -75.3},
                                "high": {"latitude": 40.0, "longitude": -75.1},
                            },
                        }
                    ]
                },
            )
        )
    ) as client:
        provider = GooglePlacesProvider("test-key", client=client)
        with pytest.raises(FailureAttributionError) as failure:
            await provider.search(
                RecommendationRequest(
                    query="coffee",
                    entity_type="restaurant",
                    context=TripContext(destination="PHL"),
                ),
                limit=3,
            )

    observation = failure.value.observation
    assert observation.category is FailureCategory.DESTINATION_UNVERIFIED
    assert observation.code == "destination_unverified"
    assert observation.safe_context["input_shape"] == "airport_code"
    assert traveler_message(observation) == (
        "I couldn’t verify the destination city from your trip data. "
        "Tell me the city and country and I’ll try again."
    )
    assert "temporarily unavailable" not in traveler_message(observation)


@pytest.mark.asyncio
async def test_valid_locality_and_expected_empty_results_create_no_failure():
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(200, json=_locality_response() if len(calls) == 1 else {"places": []})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        provider = GooglePlacesProvider("test-key", client=client)
        places = await provider.search(
            RecommendationRequest(
                query="coffee",
                entity_type="restaurant",
                context=TripContext(destination="Philadelphia"),
            ),
            limit=3,
        )

    assert places == []
    assert provider.last_failure_observations == []
