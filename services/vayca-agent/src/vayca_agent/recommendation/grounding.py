"""Cheap sourced discovery with bounded, structured verification for essential facts."""

from __future__ import annotations

import re
from datetime import UTC, datetime
from urllib.parse import quote, urlparse

import httpx

from .failures import FailureObservation, merge_observations, observation_from_exception
from .freshness import evidence_expires_at
from .geography import expanded_bounds, inside_bounds
from .intent import parse_recommendation_query
from .models import Place, ProviderEvidence


class GoogleGroundingProvider:
    name = "google_grounding"

    def __init__(self, api_key, places, *, verification_budget=2, client=None):
        if not api_key.strip():
            raise ValueError("A Grounding Lite key is required")
        if not 0 <= verification_budget <= 2:
            raise ValueError("Grounding verification budget must be between zero and two")
        self._key = api_key
        self.places = places
        self.verification_budget = verification_budget
        self._client = client or httpx.AsyncClient(timeout=45)
        self._owns_client = client is None
        self.last_search_provider_calls = 0
        self.last_search_provider_failures = 0
        self.last_failure_observations: list[FailureObservation] = []

    def _record_failure(self, observation: FailureObservation) -> None:
        self.last_failure_observations = merge_observations(
            self.last_failure_observations, [observation]
        )

    async def search(self, request, *, limit):
        self.last_failure_observations = []
        try:
            preferences = request.sightseeing
            legs = list(preferences.destination_legs) if preferences else []
            if len(legs) > 1:
                return await self._search_multi_destination(request, limit, legs)
            return await self._search_single(request, limit=limit)
        except Exception as exc:
            self.last_failure_observations = merge_observations(
                self.last_failure_observations,
                getattr(self.places, "last_failure_observations", ()),
                getattr(exc, "observation", None),
                observation_from_exception(
                    exc,
                    provider=self.name,
                    operation="grounding_search",
                    stage="provider",
                ),
            )
            raise

    async def _search_multi_destination(self, request, limit, legs):
        """Ground each ordered leg independently so a city cannot borrow another leg's facts."""

        minimum_budget = len(legs) * 2
        if request.provider_call_budget < minimum_budget:
            raise ValueError(f"A combined itinerary needs at least {minimum_budget} provider calls")
        found = []
        failures = 0
        remaining_budget = request.provider_call_budget
        for index, leg in enumerate(legs):
            legs_left = len(legs) - index
            leg_budget = max(2, remaining_budget // legs_left)
            leg_preferences = request.sightseeing.model_copy(update={"destination_legs": []})
            leg_request = request.model_copy(
                update={
                    "context": request.context.model_copy(update={"destination": leg}),
                    "sightseeing": leg_preferences,
                    "provider_call_budget": leg_budget,
                }
            )
            try:
                places = await self._search_single(
                    leg_request, limit=max(1, min(limit, 40) // len(legs))
                )
            except ValueError as exc:
                self.last_failure_observations = merge_observations(
                    self.last_failure_observations,
                    getattr(exc, "observation", None),
                    getattr(self.places, "last_failure_observations", ()),
                )
                failures += max(1, self.last_search_provider_failures)
                remaining_budget -= leg_budget
                continue
            failures += self.last_search_provider_failures
            remaining_budget -= min(leg_budget, self.last_search_provider_calls)
            for place in places:
                place.metadata.update(
                    {
                        "destination_leg": leg,
                        "destination_leg_index": index,
                    }
                )
                found.append(place)
        self.last_search_provider_calls = request.provider_call_budget - max(remaining_budget, 0)
        self.last_search_provider_failures = failures
        if not found and failures:
            raise ValueError("Combined grounded searches failed")
        return list(
            {(place.metadata.get("destination_leg"), place.id): place for place in found}.values()
        )[: min(limit, 40)]

    async def _search_single(self, request, *, limit):
        destination = request.context.destination
        if not destination:
            raise ValueError("A destination is required for grounded discovery")
        if request.provider_call_budget < 2:
            raise ValueError("Grounded discovery needs a city lookup and one search")
        self.last_search_provider_calls = 1
        self.last_search_provider_failures = 0
        bounds = await self.places._destination_bounds(destination)
        self.last_failure_observations = merge_observations(
            self.last_failure_observations,
            getattr(self.places, "last_failure_observations", ()),
        )
        preferences = request.sightseeing
        include_day_trips = bool(
            preferences and preferences.day_trip_preference == "include_day_trips"
        )
        search_bounds = expanded_bounds(bounds) if include_day_trips else bounds
        count = min(request.limit, 20)
        if preferences:
            query = (
                f"Find {count} distinct places to visit in {destination}. "
                f"Interests: {', '.join(preferences.interests)}. "
                "Include well-known and less-known sights, "
                f"with {preferences.famous_share:.0%} well-known. "
                f"Must include if in this city: {', '.join(preferences.must_see) or 'none'}. "
                "Give a short description for each place. Exclude restaurants, transport and tours."
            )
            if include_day_trips:
                query += (
                    " Include a few clearly labeled nearby day-trip destinations outside the city "
                    "boundary, reachable in roughly two hours or less."
                )
            queries = [("activity", query)]
            food = preferences.food_preferences
            if preferences.include_meals:
                dining_style = " ".join(
                    part
                    for part in (
                        preferences.plan_description
                        if preferences.plan_description != "surprise me"
                        else "",
                        "prefer local cuisine" if preferences.local_cuisine == "local" else "",
                        "open to any good cuisine" if preferences.local_cuisine == "open" else "",
                        (
                            "only fully vegetarian or vegan restaurants"
                            if preferences.vegetarian_scope == "strict"
                            else "restaurants with good vegetarian options"
                            if preferences.vegetarian_scope == "options"
                            else ""
                        ),
                    )
                    if part
                )
                meal_words = ", ".join(preferences.meal_slots) or "lunch and dinner"
                queries.append(
                    (
                        "restaurant",
                        f"Find {count} {food} {dining_style} {meal_words} restaurants and cafes "
                        f"in {destination}, with short descriptions.",
                    )
                )
        else:
            queries = [
                (request.entity_type, f"{request.query} in {destination}. Give short descriptions.")
            ]
            food = request.query
        _, dietary = parse_recommendation_query(food or "food")
        required = set(dietary.dietary_required) | set(request.constraints.dietary_required)
        found = {}
        for kind, query in queries[: min(2, request.provider_call_budget - 1)]:
            self.last_search_provider_calls += 1
            try:
                response = await self._client.post(
                    "https://mapstools.googleapis.com/mcp",
                    headers={
                        "X-Goog-Api-Key": self._key,
                        "Accept": "application/json, text/event-stream",
                    },
                    json={
                        "jsonrpc": "2.0",
                        "id": 1,
                        "method": "tools/call",
                        "params": {
                            "name": "search_places",
                            "arguments": {"text_query": query, "language_code": "en"},
                        },
                    },
                )
                response.raise_for_status()
                payload = response.json()
                if not isinstance(payload, dict):
                    raise ValueError("Grounding response was not an object")
                payload = payload.get("result", {})
                if not isinstance(payload, dict):
                    raise ValueError("Grounding result was not an object")
                if payload.get("isError"):
                    raise ValueError("Grounding search failed")
                data = payload.get("structuredContent", {})
                for place in self._normalize(
                    data,
                    kind,
                    destination,
                    search_bounds,
                    home_bounds=bounds,
                    allow_day_trips=include_day_trips,
                ):
                    found.setdefault(place.provider_id, place)
            except (httpx.HTTPError, ValueError, TypeError) as exc:
                self._record_failure(
                    observation_from_exception(
                        exc,
                        provider=self.name,
                        operation="grounding_search",
                        stage="provider",
                        safe_context={"input_shape": "grounding_query"},
                    )
                )
                self.last_search_provider_failures += 1
        if not found and self.last_search_provider_failures:
            raise ValueError("Grounding Lite is unavailable; no paid search fallback was run")

        # Verify only essential constraints, never every discovery result by default.
        remaining = min(
            self.verification_budget, request.provider_call_budget - self.last_search_provider_calls
        )
        for identity, place in list(found.items()):
            needs_details = bool(
                request.constraints.open_at
                or request.constraints.price_max is not None
                or (required and place.entity_type == "restaurant")
            )
            if not needs_details or remaining <= 0:
                continue
            remaining -= 1
            self.last_search_provider_calls += 1
            try:
                verified = await self._verify(place, dietary="vegetarian" in required)
                is_day_trip = place.metadata.get("day_trip") is True
                if (
                    verified
                    and inside_bounds(verified.latitude, verified.longitude, search_bounds)
                    and (
                        not is_day_trip
                        or not inside_bounds(verified.latitude, verified.longitude, bounds)
                    )
                ):
                    verified.metadata.update(
                        {
                            "destination_scope": {"name": destination, "bounds": bounds},
                            "discovery_provider": self.name,
                            "day_trip": is_day_trip,
                        }
                    )
                    found[identity] = verified
                else:
                    del found[identity]
            except (httpx.HTTPError, ValueError, TypeError) as exc:
                self._record_failure(
                    observation_from_exception(
                        exc,
                        provider=self.name,
                        operation="grounding_verify",
                        stage="provider",
                        safe_context={"input_shape": "place_verification"},
                    )
                )
                self.last_search_provider_failures += 1
                # Unknown dietary facts still fail the existing dietary filter.
        return list(found.values())[: min(limit, 40)]

    def _normalize(
        self,
        data,
        kind,
        destination,
        bounds,
        *,
        home_bounds=None,
        allow_day_trips=False,
    ):
        if not isinstance(data, dict) or not isinstance(data.get("places"), list):
            raise ValueError("Grounding returned no structured places")
        home_bounds = home_bounds or bounds
        paragraphs = re.split(r"\n\s*\n", str(data.get("summary", ""))[:30000])
        for index, value in enumerate(data["places"][:20]):
            if not isinstance(value, dict):
                continue
            identity = value.get("id", "")
            attribution = value.get("attribution") or {}
            links = value.get("googleMapsLinks") or {}
            coordinates = value.get("location") or {}
            types = value.get("types") if isinstance(value.get("types"), list) else []
            if not all(isinstance(item, dict) for item in (attribution, links, coordinates)):
                continue
            title = str(attribution.get("title", "")).removesuffix(" - Google Maps").strip()
            url = links.get("placeUrl") or attribution.get("url", "")
            is_day_trip = (
                allow_day_trips
                and kind == "activity"
                and inside_bounds(coordinates.get("latitude"), coordinates.get("longitude"), bounds)
                and not inside_bounds(
                    coordinates.get("latitude"), coordinates.get("longitude"), home_bounds
                )
            )
            if not (
                isinstance(identity, str)
                and re.fullmatch(r"[\w-]{1,300}", identity)
                and title
                and isinstance(url, str)
                and urlparse(url).scheme == "https"
                and urlparse(url).hostname
                in {"www.google.com", "maps.google.com", "maps.app.goo.gl"}
                and inside_bounds(coordinates.get("latitude"), coordinates.get("longitude"), bounds)
                and (
                    inside_bounds(
                        coordinates.get("latitude"), coordinates.get("longitude"), home_bounds
                    )
                    or (allow_day_trips and kind == "activity")
                )
            ):
                continue
            excerpt = next(
                (
                    paragraph
                    for paragraph in paragraphs
                    if f"[{index}]" in paragraph
                    and set(re.findall(r"\[(\d+)\]", paragraph)) == {str(index)}
                ),
                "",
            )
            description = re.sub(r"\[\d+\]|\*\*", "", excerpt).strip()
            yield Place(
                id=f"{self.name}:{identity}",
                provider=self.name,
                provider_id=identity,
                name=title[:300],
                entity_type="restaurant" if kind == "restaurant" else "activity",
                address=f"{title}, {destination}"[:500],
                website=url,
                description=("Google Maps summary: " + description)[:500]
                if description
                else "See this place on Google Maps.",
                latitude=coordinates["latitude"],
                longitude=coordinates["longitude"],
                metadata={
                    "destination_scope": {"name": destination, "bounds": bounds},
                    "existence_confidence": 0.95,
                    "evidence_source_count": 1,
                    "verification_level": "discovery",
                    "strict_vegetarian": any(
                        item in {"vegetarian_restaurant", "vegan_restaurant"} for item in types
                    ),
                    "day_trip": is_day_trip,
                    "attribution_title": attribution.get("title"),
                    "evidence_expires_at": evidence_expires_at(
                        self.name, "EXISTENCE", kind, datetime.now(UTC)
                    ).isoformat(),
                },
            )

    async def _verify(self, place, *, dietary):
        fields = self.places.field_mask.replace("places.", "") + ",regularOpeningHours,priceLevel"
        if dietary:
            fields += ",servesVegetarianFood"
        response = await self.places._client.get(
            f"{self.places._base_url}/places/{quote(place.provider_id, safe='')}",
            headers={"X-Goog-Api-Key": self.places._api_key, "X-Goog-FieldMask": fields},
        )
        response.raise_for_status()
        return self.places._normalize(response.json(), place.entity_type, 1)

    async def details(self, place):
        return place

    async def evidence(self, place):
        if place.provider == "google_places":
            return await self.places.evidence(place)
        now = datetime.now(UTC)
        return [
            ProviderEvidence(
                source_type="place_provider",
                source_name=self.name,
                signal_type="EXISTENCE",
                value=True,
                normalized_value=0.95,
                observed_at=now,
                expires_at=evidence_expires_at(self.name, "EXISTENCE", place.entity_type, now),
                reliability_weight=0.8,
            )
        ]

    async def aclose(self):
        if self._owns_client:
            await self._client.aclose()
        await self.places.aclose()
