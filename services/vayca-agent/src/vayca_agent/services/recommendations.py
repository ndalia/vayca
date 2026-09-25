"""On-demand, source-checked web options. No automatic itinerary changes."""

import ipaddress
import json
import re
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta
from typing import Literal
from urllib.parse import parse_qsl, urlencode, urlparse
from uuid import UUID, uuid4

from pydantic import BaseModel, Field
from sqlalchemy import func, select

from vayca_agent.db.models import AuditLog, DomainEvent, PlaceExternalIdentity, Trip, TripItem
from vayca_agent.domain.context import CompiledContext, ContextFact
from vayca_agent.domain.enums import TripStatus
from vayca_agent.recommendation import (
    DetourPreference,
    FailureAttributionError,
    FailureCategory,
    FailureObservation,
    LocationIntent,
    Place,
    RecommendationCandidate,
    RecommendationMode,
    ReplanState,
    TripContext,
    TripExecutionContext,
    default_engine,
    default_pack_loader,
    is_broad_sightseeing_request,
    merge_observations,
    observation_from_exception,
    parse_recommendation_query,
    primary_observation,
    terminal_observation,
    traveler_message,
)
from vayca_agent.recommendation import (
    RecommendationRequest as PipelineRequest,
)
from vayca_agent.recommendation.models import (
    FeatureContribution,
    SightseeingPreferences,
)

from .execution_trace import traced_execution
from .failure_recorder import record_failure, record_failure_observations
from .planning_learning import derive_passive_planning_signals
from .plans import agenda
from .sightseeing import build_day_draft, trip_days
from .trip_dna import build_trip_dna


class RecommendationRequest(BaseModel):
    query: str = Field(min_length=5, max_length=300)
    mode: RecommendationMode = RecommendationMode.SAFE
    sightseeing: SightseeingPreferences | None = None


class Option(BaseModel):
    title: str = Field(max_length=120)
    kind: Literal["dining", "activity"]
    location: str = Field(max_length=200)
    reason: str = Field(max_length=400)
    description: str = Field(default="", max_length=500)
    source_url: str = Field(max_length=1000)
    source_title: str = Field(max_length=150)
    reservation_url: str | None = Field(default=None, max_length=1000)
    price_level: int | None = Field(default=None, ge=1, le=4)
    rating: float | None = Field(default=None, ge=0, le=5)
    review_count: int | None = Field(default=None, ge=0)
    categories: list[str] = Field(default_factory=list, max_length=20)
    cuisines: list[str] = Field(default_factory=list, max_length=20)
    dietary_features: list[str] = Field(default_factory=list, max_length=20)
    latitude: float | None = Field(default=None, ge=-90, le=90)
    longitude: float | None = Field(default=None, ge=-180, le=180)
    outdoor: bool | None = None
    day_trip: bool = False
    destination_leg: str | None = Field(default=None, max_length=100)
    destination_leg_index: int | None = Field(default=None, ge=0, le=5)


class Options(BaseModel):
    options: list[Option] = Field(max_length=8)


def public_source(url):
    if any(character.isspace() for character in url) or "\\" in url:
        return False
    try:
        parsed = urlparse(url)
        host = parsed.hostname or ""
        if (
            parsed.scheme != "https"
            or parsed.username
            or parsed.password
            or parsed.port not in {None, 443}
            or not host
            or host == "localhost"
            or host.endswith((".localhost", ".local", ".internal"))
        ):
            return False
        try:
            return ipaddress.ip_address(host).is_global
        except ValueError:
            return "." in host
    except ValueError:
        return False


def source_key(url):
    parsed = urlparse(url)
    return parsed._replace(
        query=urlencode([(k, v) for k, v in parse_qsl(parsed.query) if not k.startswith("utm_")]),
        fragment="",
    ).geturl()


def verified_options(response):
    sources = set()
    if hasattr(response, "structured_output"):
        sources.update(source_key(url) for url in response.provider_metadata.get("source_urls", []))
        parsed = response.structured_output
    else:
        for item in response.output:
            if getattr(item, "type", None) == "web_search_call":
                for source in getattr(getattr(item, "action", None), "sources", None) or []:
                    url = (
                        source.get("url")
                        if isinstance(source, dict)
                        else getattr(source, "url", None)
                    )
                    if url:
                        sources.add(source_key(url))
            for content in getattr(item, "content", []):
                for annotation in getattr(content, "annotations", []):
                    if getattr(annotation, "type", None) == "url_citation":
                        sources.add(source_key(annotation.url))
        parsed = response.output_parsed
    if not isinstance(parsed, Options):
        return []
    options = []
    for option in parsed.options:
        value = option.model_dump()
        booking = option.reservation_url
        if not (
            option.kind == "dining"
            and booking
            and public_source(booking)
            and source_key(booking) in sources
        ):
            value["reservation_url"] = None
        if source_key(option.source_url) not in sources or not public_source(option.source_url):
            if not value["reservation_url"]:
                continue
            # A retrieved booking page can also be the source; never retain a guessed homepage.
            value["source_url"] = value["reservation_url"]
            value["source_title"] = "Reservation page"
        options.append(value)
    return options


def _recommendation_pack(query: str):
    dining_terms = (
        "restaurant",
        "dinner",
        "lunch",
        "breakfast",
        "eat",
        "food",
        "cafe",
        "coffee",
        "dessert",
        "sushi",
        "icecream",
    )
    normalized = " ".join(query.casefold().replace("-", " ").split())
    words = set(re.findall(r"[a-z]+", normalized))
    pack_id = (
        "restaurants"
        if words.intersection(dining_terms) or "ice cream" in normalized
        else "general"
    )
    return default_pack_loader().load(pack_id)


async def _route_refined_draft(coordinator, options, view, sightseeing, draft, *, budget):
    """Verify only transitions in the spatial draft, then rerun the deterministic scheduler."""

    routing_provider = getattr(coordinator, "routing_provider", None)
    if not options or not draft or not getattr(routing_provider, "verified", False):
        return draft, {"calls": 0, "failures": 0, "verified_legs": 0}
    pairs = []
    for day in draft.get("days", []):
        schedule = day.get("schedule") or []
        for previous, current in zip(schedule, schedule[1:]):
            pair = (
                previous.get("option_index"),
                current.get("option_index"),
                current.get("travel_mode") or sightseeing.transport_mode,
            )
            if pair not in pairs:
                pairs.append(pair)
    limit = min(20, max(0, int(budget)))
    matrix, failures = {}, 0
    for first_index, second_index, mode in pairs[:limit]:
        if not isinstance(first_index, int) or not isinstance(second_index, int):
            continue
        first, second = options[first_index], options[second_index]
        if first.get("latitude") is None or second.get("latitude") is None:
            continue
        route_mode = "transit" if mode in {"metro", "bus"} else mode
        origin = f"{first['latitude']:.6f},{first['longitude']:.6f}"
        destination = f"{second['latitude']:.6f},{second['longitude']:.6f}"
        try:
            route = await routing_provider.route(origin, destination, travel_mode=route_mode)
            if not getattr(route, "verified", False):
                raise ValueError("route estimate was not verified")
            matrix[(first_index, second_index)] = route
        except Exception:
            failures += 1
    if not matrix:
        return draft, {"calls": min(len(pairs), limit), "failures": failures, "verified_legs": 0}
    refined = build_day_draft(
        options,
        view,
        sightseeing,
        route_matrix=matrix,
        passive_signals=draft.get("passive_signals") or {},
    )
    return refined, {
        "calls": min(len(pairs), limit),
        "failures": failures,
        "verified_legs": len(matrix),
    }


def rank_verified_options(
    options,
    *,
    query,
    destination,
    trip_id,
    user_id,
    interests="",
    request_id=None,
    pipeline_request=None,
):
    """Rank only source-verified options; retrieval and source checks stay authoritative."""

    pack = _recommendation_pack(query)
    entity_type = pack.manifest.entity_type
    parsed_intent, parsed_constraints = parse_recommendation_query(
        " ".join(part for part in (query, interests) if part)
    )
    request = pipeline_request or PipelineRequest(
        request_id=request_id or uuid4(),
        user_id=user_id,
        entity_type=entity_type,
        query=query,
        intent=parsed_intent,
        constraints=parsed_constraints,
        context=TripContext(trip_id=trip_id, destination=destination),
        limit=min(len(options), 3) or 1,
        pack_id=pack.id,
        pack_version=pack.version,
    )
    candidates = [
        {
            "option": option,
            "place": Place(
                id=source_key(option["source_url"]),
                entity_type=("restaurant" if option["kind"] == "dining" else option["kind"]),
                provider="web_search",
                provider_id=source_key(option["source_url"]),
                name=option["title"],
                address=option["location"],
                categories=option.get("categories", []),
                cuisines=option.get("cuisines", []),
                price_level=option.get("price_level"),
                rating=option.get("rating"),
                review_count=option.get("review_count"),
                dietary_features=option.get("dietary_features", []),
                latitude=option.get("latitude"),
                longitude=option.get("longitude"),
                description=option["reason"],
                metadata={"outdoor": option.get("outdoor", False)},
            ),
        }
        for option in options
    ]
    result = default_engine().rank(
        request,
        [
            RecommendationCandidate(place=item["place"], retrieval_position=index)
            for index, item in enumerate(candidates, 1)
        ],
        pack,
    )
    options_by_id = {
        source_key(item["option"]["source_url"]): item["option"] for item in candidates
    }
    ranked_options = []
    for ranked in result.results:
        option = dict(options_by_id[ranked.place.provider_id or ranked.place.id])
        option["score"] = round(ranked.score, 4)
        option["ranking"] = {
            "pack_id": result.pack_id,
            "pack_version": result.pack_version,
            "strategy": result.ranking_strategy,
            "ranking_version": pack.ranking.version,
            "reasons": ranked.reasons,
            "features": [contribution.model_dump() for contribution in ranked.contributions],
        }
        ranked_options.append(option)
    return ranked_options, result


def _reflect_ranked_options(options, ranking):
    by_id = {source_key(item["source_url"]): item for item in options}
    reflected = []
    for ranked in ranking.results:
        option = by_id.get(ranked.place.provider_id or ranked.place.id)
        if option is None:
            continue
        option = dict(option)
        option["score"] = round(ranked.score, 4)
        option["ranking"] = {
            **option.get("ranking", {}),
            "reasons": ranked.reasons,
            "features": [item.model_dump() for item in ranked.contributions],
        }
        reflected.append(option)
    return reflected


def _attach_canonical_place_ids(options, canonical_places, request_id):
    """Bind stored options to canonical places from their persisted request candidates."""
    by_provider_id: dict[str, set[tuple[str, str, UUID]]] = {}
    for (provider, provider_id), canonical_place_id in canonical_places.items():
        by_provider_id.setdefault(provider_id, set()).add(
            (provider, provider_id, canonical_place_id)
        )
    attached = []
    for option in options:
        option = dict(option)
        option.pop("canonical_place_id", None)
        source_url = option.get("source_url")
        references = {
            str(value)
            for value in (
                option.get("place_id"),
                option.get("google_place_id"),
                source_key(source_url) if isinstance(source_url, str) else None,
            )
            if value
        }
        matches = {
            candidate for reference in references for candidate in by_provider_id.get(reference, ())
        }
        if len(matches) == 1:
            provider, provider_id, canonical_place_id = next(iter(matches))
            option["canonical_place_id"] = str(canonical_place_id)
            provenance = option.get("provenance")
            option["provenance"] = {
                **(provenance if isinstance(provenance, Mapping) else {}),
                "provider": provider,
                "provider_id": provider_id,
                "recommendation_request_id": str(request_id),
            }
        attached.append(option)
    return attached


async def _apply_prior_trip_loves(coordinator, tenant_id, user_id, ranking):
    """Apply a small, exact-place preference after retrieval and hard filtering."""
    if not ranking or not ranking.results:
        return ranking
    keys = set()
    for item in ranking.results:
        keys.add((item.place.provider, item.place.provider_id or item.place.id))
        google_place_id = item.place.metadata.get("google_place_id")
        if google_place_id:
            keys.add(("google_places", str(google_place_id)))
    async with coordinator._unit_of_work() as uow:
        identities = (
            await uow.repository.session.scalars(
                select(PlaceExternalIdentity).where(
                    PlaceExternalIdentity.tenant_id == tenant_id,
                    PlaceExternalIdentity.provider.in_({provider for provider, _ in keys}),
                    PlaceExternalIdentity.provider_place_id.in_({place_id for _, place_id in keys}),
                )
            )
        ).all()
        canonical_ids = {
            (row.provider, row.provider_place_id): row.place_id
            for row in identities
            if (row.provider, row.provider_place_id) in keys
        }
        place_ids = set(canonical_ids.values())
        events = (
            (
                await uow.repository.session.scalars(
                    select(DomainEvent).where(
                        DomainEvent.tenant_id == tenant_id,
                        DomainEvent.actor_user_id == user_id,
                        DomainEvent.aggregate_type == "place",
                        DomainEvent.aggregate_id.in_(place_ids),
                        DomainEvent.event_type == "places.interaction",
                        DomainEvent.payload["event_type"].as_string() == "liked",
                        DomainEvent.payload["context"]["source"].as_string()
                        == "post_trip_feedback",
                    )
                )
            ).all()
            if place_ids
            else []
        )
        event_rows = []
        item_ids = set()
        trip_ids = set()
        for event in events:
            try:
                context = (event.payload or {}).get("context") or {}
                item_id = UUID(str(context["trip_item_id"]))
                trip_id = UUID(str((event.payload or {})["trip_id"]))
            except (KeyError, TypeError, ValueError):
                continue
            event_rows.append((event, item_id, trip_id))
            item_ids.add(item_id)
            trip_ids.add(trip_id)
        past_items = (
            {
                (item.trip_id, item.id): item
                for item in (
                    await uow.repository.session.scalars(
                        select(TripItem)
                        .join(
                            Trip,
                            (Trip.tenant_id == TripItem.tenant_id) & (Trip.id == TripItem.trip_id),
                        )
                        .where(
                            TripItem.tenant_id == tenant_id,
                            TripItem.id.in_(item_ids),
                            TripItem.trip_id.in_(trip_ids),
                            Trip.owner_user_id == user_id,
                            Trip.status == TripStatus.COMPLETED,
                        )
                    )
                ).all()
            }
            if event_rows
            else {}
        )
        loved_ids = set()
        for event, item_id, trip_id in event_rows:
            item = past_items.get((trip_id, item_id))
            if item is None or item.starts_at is None or item.starts_at > datetime.now(UTC):
                continue
            metadata = item.metadata_json or {}
            place_ref = metadata.get("canonical_place_id") or metadata.get("place_id")
            try:
                place_ref_id = UUID(str(place_ref))
            except (TypeError, ValueError):
                continue
            if (
                item.kind.value != "flight"
                and metadata.get("plan_status", "imported") not in {"cancelled", "idea"}
                and metadata.get("plan_visibility") != "hidden_duplicate"
                and place_ref_id == event.aggregate_id
            ):
                loved_ids.add(event.aggregate_id)
    if not loved_ids:
        return ranking
    results = []
    for item in ranking.results:
        identity_keys = [(item.place.provider, item.place.provider_id or item.place.id)]
        google_place_id = item.place.metadata.get("google_place_id")
        if google_place_id:
            identity_keys.append(("google_places", str(google_place_id)))
        matched_place_ids = {canonical_ids[key] for key in identity_keys if key in canonical_ids}
        place_id = next(iter(matched_place_ids)) if len(matched_place_ids) == 1 else None
        if place_id not in loved_ids:
            results.append(item)
            continue
        contributions = [
            feature.model_copy(
                update={
                    "weight": feature.weight * 0.9,
                    "contribution": feature.contribution * 0.9,
                }
            )
            for feature in item.contributions
        ]
        contributions.append(
            FeatureContribution(
                name="prior_trip_love",
                raw_value=1,
                normalized_value=1,
                weight=0.1,
                contribution=0.1,
                explanation="You loved this place on a past trip",
            )
        )
        score = item.score * 0.9 + 0.1
        breakdown = (
            item.score_breakdown.model_copy(update={"personalization": 1, "final": score})
            if item.score_breakdown
            else None
        )
        results.append(
            item.model_copy(
                update={
                    "score": score,
                    "contributions": contributions,
                    "reasons": ["You loved this place on a past trip", *item.reasons][:10],
                    "score_breakdown": breakdown,
                }
            )
        )
    results.sort(key=lambda item: (-item.score, item.retrieval_position, item.place.id))
    ranked_by_identity = {
        (item.place.provider, item.place.provider_id or item.place.id): (index, item)
        for index, item in enumerate(results, 1)
    }
    evaluations = []
    for evaluation in ranking.candidate_evaluations:
        match = ranked_by_identity.get(
            (evaluation.place.provider, evaluation.place.provider_id or evaluation.place.id)
        )
        evaluations.append(
            evaluation.model_copy(
                update={
                    "rank_position": match[0] if match else None,
                    "score": match[1].score if match else None,
                    "contributions": match[1].contributions if match else [],
                    "reasons": match[1].reasons if match else [],
                }
            )
        )
    return ranking.model_copy(update={"results": results, "candidate_evaluations": evaluations})


def _google_options(result):
    """Turn ranked Google Places into the existing read-only option contract."""

    options = []
    for ranked in result.results:
        place = ranked.place
        source_url = place.website
        if not source_url or not public_source(source_url):
            continue
        options.append(
            Option(
                title=place.name,
                kind="dining" if place.entity_type == "restaurant" else "activity",
                location=place.address or "See Google Maps",
                reason="; ".join(ranked.reasons[:2]) or "Matches your request.",
                description=place.description[:500],
                source_url=source_url,
                source_title="Google Maps",
                price_level=place.price_level,
                rating=place.rating,
                review_count=place.review_count,
                categories=place.categories[:20],
                cuisines=place.cuisines[:20],
                dietary_features=place.dietary_features[:20],
                latitude=place.latitude,
                longitude=place.longitude,
                outdoor=place.metadata.get("outdoor")
                if isinstance(place.metadata.get("outdoor"), bool)
                else None,
            ).model_dump()
            | {
                "place_id": place.metadata.get("google_place_id") or place.provider_id or place.id,
                "verification_level": place.metadata.get("verification_level", "checked"),
                "discovery_lane": place.metadata.get("discovery_lane"),
                "regular_opening_hours": place.metadata.get("regular_opening_hours"),
                "search_interest": place.metadata.get("search_interest"),
                "destination_scope": place.metadata.get("destination_scope"),
                "day_trip": place.metadata.get("day_trip", False),
                "destination_leg": place.metadata.get("destination_leg"),
                "destination_leg_index": place.metadata.get("destination_leg_index"),
            }
        )
    return options


def _compiled_facts(compiled: CompiledContext) -> list[ContextFact]:
    return [*compiled.hard_constraints, *compiled.soft_preferences]


def _compiled_fact_text(fact: ContextFact) -> str | None:
    kind = fact.kind
    value = fact.value
    if kind == "budget":
        amount, currency = value.get("amount"), value.get("currency")
        if isinstance(amount, (int, float)) and not isinstance(amount, bool) and currency:
            return f"budget: {amount:g} {currency}"
        return None
    text = value.get("text")
    return " ".join(text.split()) if isinstance(text, str) and text.strip() else None


def _compiled_preference_text(compiled: CompiledContext) -> list[str]:
    return list(
        dict.fromkeys(
            text
            for fact in compiled.soft_preferences
            if (text := _compiled_fact_text(fact)) and fact.kind not in {"recommendation", "trust"}
        )
    )


def _compiled_dietary_constraints(compiled: CompiledContext) -> list[str]:
    canonical = {
        "gluten free": "gluten-free",
        "gluten-free": "gluten-free",
    }
    values = []
    for fact in compiled.hard_constraints:
        if fact.kind != "dietary":
            continue
        text = _compiled_fact_text(fact)
        if text:
            normalized = " ".join(text.casefold().split())
            values.append(canonical.get(normalized, normalized))
    return list(dict.fromkeys(values))


def _compiled_provenance_keys(compiled: CompiledContext) -> list[str]:
    return list(dict.fromkeys(fact.provenance.source_id for fact in _compiled_facts(compiled)))


def _compiled_constraint_text(compiled: CompiledContext) -> list[str]:
    """Keep structured dollar budgets out of qualitative price-level parsing."""

    return [
        text
        for fact in compiled.hard_constraints
        if fact.kind not in {"budget", "recommendation", "trust"}
        and (text := _compiled_fact_text(fact))
    ]


def _trip_recommendation_context(
    view,
    query: str,
    *,
    received_at: datetime | None = None,
    preference_text: str = "",
):
    """Derive bounded route context from known itinerary items; never invent a location."""

    lowered = f"{query} {preference_text}".casefold()
    location_intent = LocationIntent.FLEXIBLE
    if any(term in lowered for term in ("along the way", "on the way", "between")):
        location_intent = LocationIntent.ALONG_ROUTE
    elif "next stop" in lowered or "next activity" in lowered or "near there" in lowered:
        location_intent = LocationIntent.NEAR_NEXT_ITINERARY_STOP
    elif "before that" in lowered or "before my reservation" in lowered:
        location_intent = LocationIntent.WITHIN_ITINERARY_GAP
    elif "hotel" in lowered:
        location_intent = LocationIntent.NEAR_HOTEL
    elif any(term in lowered for term in ("nearby", "near me", "around here")):
        location_intent = LocationIntent.NEAR_CURRENT_LOCATION
    detour = DetourPreference.UNKNOWN
    if any(
        term in lowered
        for term in (
            "nothing out of the way",
            "stay close",
            "close to the itinerary",
            "keep it on route",
            "less backtracking",
        )
    ):
        detour = DetourPreference.MINIMIZE_DETOURS
    elif any(
        term in lowered
        for term in (
            "worth going out of the way",
            "absolute best",
            "worth the detour",
            "make it a destination",
            "detour for a great meal",
        )
    ):
        detour = DetourPreference.DESTINATION_WORTHY
    now = received_at or datetime.now(UTC)
    scheduled = [
        item
        for item in view["items"]
        if item.get("starts_at") and item.get("status") != "cancelled"
    ]
    upcoming = next(
        (item for item in scheduled if datetime.fromisoformat(item["starts_at"]) >= now),
        None,
    )
    previous = next(
        (item for item in reversed(scheduled) if datetime.fromisoformat(item["starts_at"]) < now),
        None,
    )
    available = None
    if upcoming:
        available = max(
            0,
            min(
                1440,
                int((datetime.fromisoformat(upcoming["starts_at"]) - now).total_seconds() / 60),
            ),
        )
    locations = [
        item.get("location")
        for item in scheduled
        if isinstance(item.get("location"), str) and item["location"].strip()
    ]
    upcoming_items = [
        item for item in scheduled if datetime.fromisoformat(item["starts_at"]) >= now
    ]
    user_state = next(
        (
            state
            for state, terms in {
                "tired": ("tired", "exhausted"),
                "hungry": ("hungry",),
                "running late": ("running late", "behind schedule", "delayed"),
                "running early": ("running early", "early"),
                "less walking": ("less walking", "not much walking"),
            }.items()
            if any(term in lowered for term in terms)
        ),
        None,
    )
    travel_mode = next(
        (mode for mode in ("walking", "driving", "transit", "bicycling") if mode in lowered),
        None,
    )
    replan_terms = any(
        term in lowered
        for term in (
            "skip",
            "earlier",
            "later",
            "replan",
            "change the plan",
            "running late",
            "running early",
            "less walking",
            "more time",
        )
    )
    fixed_commitment_ids = []
    for item in upcoming_items:
        try:
            fixed_commitment_ids.append(UUID(item["id"]))
        except (TypeError, ValueError):
            continue
    hotel_location = next(
        (item.get("location") for item in scheduled if item.get("kind") == "hotel"),
        None,
    )
    execution = TripExecutionContext(
        current_time=now,
        current_location=previous.get("location") if previous else None,
        previous_stop=previous.get("location") if previous else None,
        current_stop=previous.get("location") if previous else None,
        next_stop=upcoming.get("location") if upcoming else None,
        upcoming_stops=list(dict.fromkeys(locations))[:20],
        hotel_location=hotel_location,
        travel_mode=travel_mode,
        available_minutes=available,
        user_state=user_state,
        location_source="itinerary_stop" if previous else None,
        expires_at=now + timedelta(minutes=30),
    )
    replan = (
        ReplanState(
            objectives=[query[:300]],
            constraints=[
                value
                for value in (
                    "protect upcoming commitments" if upcoming else None,
                    f"available_minutes={available}" if available is not None else None,
                    user_state,
                )
                if value
            ],
            requested_at=now,
            fixed_commitment_ids=fixed_commitment_ids,
        )
        if replan_terms
        else None
    )
    return TripContext(
        trip_id=None,
        destination=view["trip"]["destination"],
        current_location=previous.get("location") if previous else None,
        next_commitment_location=upcoming.get("location") if upcoming else None,
        location_intent=location_intent,
        detour_preference=detour,
        route_origin=previous.get("location") if previous else None,
        route_destination=upcoming.get("location") if upcoming else None,
        available_minutes=available,
        next_stop_at=datetime.fromisoformat(upcoming["starts_at"]) if upcoming else None,
        hotel_location=hotel_location,
        current_user_state=user_state,
        execution=execution,
        replan=replan,
    )


def _failure_fixture_id(view: Mapping[str, object]) -> str | None:
    """Attach a catalog fixture only for the known synthetic circular-flight case."""

    trip = view.get("trip")
    destination = str(trip.get("destination") or "").casefold() if isinstance(trip, Mapping) else ""
    items = view.get("items")
    flights = (
        [item for item in items if isinstance(item, Mapping) and item.get("kind") == "flight"]
        if isinstance(items, list)
        else []
    )
    routes = []
    for item in flights:
        metadata = item.get("metadata")
        metadata = metadata if isinstance(metadata, Mapping) else {}
        departure = str(metadata.get("departure_airport") or item.get("location") or "").upper()
        arrival = str(metadata.get("arrival_airport") or "").upper()
        routes.append((departure, arrival))
    if destination in {"phl", "philadelphia"} and routes[:2] == [("PHL", "ORD"), ("ORD", "PHL")]:
        return "traveler.circular-flight-destination"
    return None


def _with_failure_fixture(
    observations: Sequence[FailureObservation], fixture_id: str | None
) -> list[FailureObservation]:
    if not fixture_id:
        return list(observations)
    return [
        item.model_copy(update={"safe_context": {**item.safe_context, "fixture_id": fixture_id}})
        for item in observations
    ]


@traced_execution("vayca.trip_generation")
async def recommend(
    coordinator,
    scope,
    query,
    *,
    interests="",
    run_id=None,
    received_at=None,
    mode=RecommendationMode.SAFE,
    sightseeing=None,
):
    tenant_id, user_id, trip_id = scope
    failure_fixture_id = None
    backend = getattr(coordinator, "recommendation_backend", "web")
    if backend in {"google_places", "overture_google", "google_grounding"}:
        if coordinator.place_provider is None:
            observation = FailureObservation(
                category=FailureCategory.CONFIGURATION,
                code="provider_not_configured",
                stage="configuration",
                operation="recommendations",
                provider=backend,
                safe_context={"phase": "startup"},
            )
            await record_failure(
                coordinator,
                tenant_id=tenant_id,
                user_id=user_id,
                trip_id=trip_id,
                observation=observation,
            )
            error = FailureAttributionError(traveler_message(observation), observation)
            error._vayca_failure_recorded = True
            raise error from None
    elif coordinator.recommendation_client is None and coordinator.recommendation_provider is None:
        observation = FailureObservation(
            category=FailureCategory.CONFIGURATION,
            code="provider_not_configured",
            stage="configuration",
            operation="recommendations",
            provider="web",
            safe_context={"phase": "startup"},
        )
        await record_failure(
            coordinator,
            tenant_id=tenant_id,
            user_id=user_id,
            trip_id=trip_id,
            observation=observation,
        )
        error = FailureAttributionError(
            traveler_message(observation, place_search=False), observation
        )
        error._vayca_failure_recorded = True
        raise error from None
    if sightseeing is not None:
        sightseeing = SightseeingPreferences.model_validate(sightseeing)
        if backend not in {"google_places", "overture_google", "google_grounding"}:
            observation = FailureObservation(
                category=FailureCategory.CONFIGURATION,
                code="provider_not_configured",
                stage="configuration",
                operation="recommendations",
                provider=backend,
                safe_context={"phase": "sightseeing"},
            )
            await record_failure(
                coordinator,
                tenant_id=tenant_id,
                user_id=user_id,
                trip_id=trip_id,
                observation=observation,
            )
            error = FailureAttributionError(traveler_message(observation), observation)
            error._vayca_failure_recorded = True
            raise error from None
    recommendation_request_id = uuid4()
    pack = default_pack_loader().load("general") if sightseeing else _recommendation_pack(query)
    context_task = (
        "itinerary" if sightseeing else "dining" if pack.id == "restaurants" else "activity"
    )
    async with coordinator._unit_of_work() as uow:
        repo = uow.repository
        view = await agenda(repo, *scope)
        failure_fixture_id = _failure_fixture_id(view)
        if sightseeing and len(sightseeing.destination_legs) > len(trip_days(view)):
            raise ValueError("Choose fewer cities or add dates: each city needs at least one day.")
        user = await repo.get_user(tenant_id, user_id)
        await repo.session.refresh(user, with_for_update=True)
        trip = await repo.get_trip(tenant_id, trip_id)
        from .shared_context import compile_trip_context

        compiled = await compile_trip_context(repo, tenant_id, user_id, trip_id, context_task)
        compiled_facts = _compiled_facts(compiled)
        preference_text = _compiled_preference_text(compiled)
        constraint_text = _compiled_constraint_text(compiled)
        participant_user_ids = [user_id] if len(compiled.participant_ids) == 1 else []
        taste_evidence_keys = _compiled_provenance_keys(compiled)
        trip_dna = build_trip_dna(
            trip,
            await repo.list_trip_items(tenant_id, trip_id),
            compiled_facts,
        )
        taste_evidence = preference_text[:10]
        passive_signals = {}
        if sightseeing:
            passive_events = (
                await repo.session.scalars(
                    select(DomainEvent)
                    .where(
                        DomainEvent.tenant_id == tenant_id,
                        DomainEvent.actor_user_id == user_id,
                        DomainEvent.event_type == "places.interaction",
                    )
                    .order_by(DomainEvent.created_at.desc())
                    .limit(200)
                )
            ).all()
            passive_signals = derive_passive_planning_signals(passive_events)
        if sightseeing:
            preference_parts = [*preference_text, interests.strip()]
            if sightseeing.plan_description and sightseeing.plan_description != "surprise me":
                preference_parts.append(sightseeing.plan_description)
            if sightseeing.local_cuisine == "local":
                preference_parts.append("prefer local cuisine")
            elif sightseeing.local_cuisine == "open":
                preference_parts.append("open to any good cuisine")
            if sightseeing.vegetarian_scope == "strict":
                preference_parts.append("only fully vegetarian or vegan restaurants")
            elif sightseeing.vegetarian_scope == "options":
                preference_parts.append("restaurants with good vegetarian options")
            if sightseeing.shopping_interests:
                preference_parts.append(f"shopping: {sightseeing.shopping_interests}")
            if sightseeing.destination_legs:
                preference_parts.append("route legs: " + " → ".join(sightseeing.destination_legs))
            preference_parts.extend(
                [
                    f"comfortable walking up to {sightseeing.max_walk_minutes} minutes",
                    {
                        "clustered": "keep stops in one walkable cluster",
                        "mixed": "mix nearby clusters",
                        "spread": "spread out for the best individual picks",
                    }[sightseeing.walking_style],
                ]
            )
            effective_interests = "; ".join(
                dict.fromkeys(part.strip() for part in preference_parts if part and part.strip())
            )[:500]
        else:
            effective_interests = "; ".join(
                dict.fromkeys(
                    part.strip()
                    for part in (interests.strip(), *preference_text)
                    if part and part.strip()
                )
            )[:500]
        count = await repo.session.scalar(
            select(func.count())
            .select_from(AuditLog)
            .where(
                AuditLog.tenant_id == tenant_id,
                AuditLog.actor_user_id == user_id,
                AuditLog.event_type == "agent.recommendation_requested",
                AuditLog.created_at > datetime.now(UTC) - timedelta(hours=1),
            )
        )
        if count >= 5:
            raise ValueError("You've reached the five-search hourly limit. Try again later.")
        await repo.create_audit_log(
            tenant_id,
            actor_user_id=user_id,
            event_type="agent.recommendation_requested",
            entity_type="trip",
            entity_id=trip_id,
            details={
                "status": "requested",
                "request_id": str(recommendation_request_id),
                "pack_id": pack.id,
                "pack_version": pack.version,
                "taste_evidence_count": len(taste_evidence),
                "trip_dna_version": trip_dna.version,
                "trip_dna_item_count": trip_dna.item_count,
            },
        )
    context = _trip_recommendation_context(
        view,
        query,
        preference_text=effective_interests,
        received_at=received_at,
    )
    context = context.model_copy(update={"trip_id": trip_id})
    if sightseeing:
        context = TripContext(trip_id=trip_id, destination=view["trip"]["destination"])
    parsed_intent, parsed_constraints = parse_recommendation_query(
        " ".join(
            part
            for part in (
                query,
                interests.strip(),
                sightseeing.food_preferences if sightseeing else "",
                *constraint_text,
            )
            if part
        )
    )
    parsed_constraints = parsed_constraints.model_copy(
        update={
            "dietary_required": list(
                dict.fromkeys(
                    [
                        *parsed_constraints.dietary_required,
                        *_compiled_dietary_constraints(compiled),
                    ]
                )
            )
        }
    )
    # Web search is source-checked discovery, not a quality endorsement.
    pipeline_mode = (
        RecommendationMode.DISCOVERY
        if backend in {"web", "google_grounding"} and mode == RecommendationMode.SAFE
        else mode
    )
    requested_limit = 8 if is_broad_sightseeing_request(query) else 3
    if sightseeing:
        requested_limit = min(
            180,
            len(trip_days(view)) * (sightseeing.stops_per_day + len(sightseeing.meal_slots)) * 2,
        )
    pipeline_request = PipelineRequest(
        request_id=recommendation_request_id,
        user_id=user_id,
        participant_user_ids=participant_user_ids,
        entity_type=pack.manifest.entity_type,
        query=query,
        intent=parsed_intent,
        constraints=parsed_constraints,
        context=context,
        limit=requested_limit,
        planning_days=len(trip_days(view)) if sightseeing else None,
        sightseeing=sightseeing,
        pack_id=pack.id,
        pack_version=pack.version,
        policy=getattr(coordinator, "recommendation_policy", "PROVEN_ONLY"),
        mode=pipeline_mode,
        provider_call_budget=getattr(coordinator, "recommendation_provider_call_budget", 12),
    )
    store = getattr(coordinator, "recommendation_store", None)
    store_started = False
    ranking = None
    result = None
    messages = [
        {
            "role": "system",
            "content": pack.prompt("intent"),
        },
        {
            "role": "user",
            "content": json.dumps(
                {
                    "query": query,
                    "trip_interests": effective_interests,
                    "destination": view["trip"]["destination"],
                    "destination_legs": list(sightseeing.destination_legs) if sightseeing else [],
                    "dates": [view["trip"]["starts_on"], view["trip"]["ends_on"]],
                    "trip_style": trip_dna.context(),
                    "route_context": context.model_dump(mode="json"),
                    "busy_windows": [
                        {"start": item["starts_at"], "end": item["ends_at"]}
                        for item in view["items"]
                        if item["status"] != "cancelled"
                    ][:30],
                }
            ),
        },
    ]
    try:
        if store is not None:
            await store.start_request(
                tenant_id,
                user_id,
                pipeline_request,
                agent_run_id=run_id,
                taste_evidence_keys=taste_evidence_keys,
            )
            store_started = True
        if backend in {"google_places", "overture_google", "google_grounding"}:
            ranking = await default_engine().recommend(
                coordinator.place_provider,
                pipeline_request,
                pack,
                routing_provider=getattr(coordinator, "routing_provider", None),
            )
            ranking = await _apply_prior_trip_loves(coordinator, tenant_id, user_id, ranking)
            options = _google_options(ranking)
            result = None
        else:
            from .modeling import ModelRequest, ModelRouter, ModelTask, ModelTier, OpenAIProvider

            router = getattr(coordinator, "model_router", None)
            provider = getattr(coordinator, "recommendation_provider", None)
            if (
                router is None
                and provider is None
                and coordinator.recommendation_client is not None
            ):
                provider = OpenAIProvider(
                    coordinator.recommendation_client, coordinator.recommendation_model
                )
                router = ModelRouter({ModelTier.BALANCED: provider})
            if router is None or provider is None:
                raise ValueError("Web recommendations are not configured.")
            result = await router.generate_structured(
                ModelRequest(
                    messages=messages,
                    task_type=ModelTask.RECOMMENDATION_RESEARCH.value,
                    response_schema=Options,
                    tool_definitions=[{"type": "web_search"}],
                    tool_choice="required",
                    max_output_tokens=2600 if requested_limit > 3 else 1500,
                    metadata={
                        "max_tool_calls": 1,
                        "include": ["web_search_call.action.sources"],
                        "tenant_id": str(tenant_id),
                        "user_id": str(user_id),
                        "run_id": run_id,
                        "request_id": str(recommendation_request_id),
                        "pack_id": pack.id,
                        "pack_version": pack.version,
                        "ranking_version": pack.ranking.version,
                        "prompt_version": f"pack:{pack.id}:{pack.version}",
                        "policy_version": "policy-v1",
                    },
                    provider_override=provider,
                ),
                verify=lambda response: isinstance(response.structured_output, Options),
            )
            verified = verified_options(result)
            options, ranking = rank_verified_options(
                verified,
                query=query,
                destination=view["trip"]["destination"],
                trip_id=trip_id,
                user_id=user_id,
                interests=effective_interests,
                request_id=recommendation_request_id,
                pipeline_request=pipeline_request,
            )
            ranking = await _apply_prior_trip_loves(coordinator, tenant_id, user_id, ranking)
            options = _reflect_ranked_options(options, ranking)
        if store is not None:
            canonical_places = await store.complete_request(
                tenant_id, user_id, pipeline_request, ranking
            )
            options = _attach_canonical_place_ids(
                options, canonical_places or {}, recommendation_request_id
            )
        await record_failure_observations(
            coordinator,
            tenant_id=tenant_id,
            user_id=user_id,
            trip_id=trip_id,
            run_id=run_id,
            request_id=recommendation_request_id,
            recommendation_request_id=recommendation_request_id,
            observations=_with_failure_fixture(
                getattr(ranking, "failure_observations", ()), failure_fixture_id
            ),
        )
    except Exception as exc:
        observations = merge_observations(
            getattr(exc, "_vayca_failure_observations", ()),
            getattr(exc, "observation", None),
            getattr(getattr(coordinator, "place_provider", None), "last_failure_observations", ()),
            observation_from_exception(
                exc,
                provider=backend
                if backend in {"google_places", "overture_google", "google_grounding"}
                else "agent",
                operation="recommendations",
                stage="provider"
                if backend in {"google_places", "overture_google", "google_grounding"}
                else "agent",
            ),
        )
        observations = _with_failure_fixture(observations, failure_fixture_id)
        primary = primary_observation(observations)
        if primary is None:
            primary = observation_from_exception(
                exc, provider=backend, operation="recommendations", stage="agent"
            )
            observations = [primary]
        terminal = terminal_observation(
            primary,
            provider=backend,
            operation="recommendations",
        )
        observations = merge_observations(observations, terminal)
        failure_ids = await record_failure_observations(
            coordinator,
            tenant_id=tenant_id,
            user_id=user_id,
            trip_id=trip_id,
            run_id=run_id,
            request_id=recommendation_request_id,
            recommendation_request_id=recommendation_request_id,
            observations=observations,
            terminal_fingerprint=terminal.fingerprint,
        )
        if store is not None and store_started:
            try:
                await store.fail_request(
                    tenant_id,
                    user_id,
                    recommendation_request_id,
                    error_code=primary.code,
                )
            except Exception:
                pass
        try:
            async with coordinator._unit_of_work() as uow:
                await uow.repository.create_audit_log(
                    tenant_id,
                    actor_user_id=user_id,
                    event_type="agent.recommendation_failed",
                    entity_type="trip",
                    entity_id=trip_id,
                    details={
                        "status": "failed",
                        "request_id": str(recommendation_request_id),
                        "failure_ids": [str(value) for value in failure_ids],
                        "failure_codes": [item.code for item in observations],
                    },
                )
        except Exception:
            pass
        error = FailureAttributionError(
            traveler_message(
                primary,
                place_search=backend in {"google_places", "overture_google", "google_grounding"},
            ),
            primary,
        )
        error._vayca_failure_recorded = True
        raise error from None
    itinerary = None
    route_telemetry = {"calls": 0, "failures": 0, "verified_legs": 0}
    if sightseeing:
        itinerary = build_day_draft(options, view, sightseeing, passive_signals=passive_signals)
        itinerary, route_telemetry = await _route_refined_draft(
            coordinator,
            options,
            view,
            sightseeing,
            itinerary,
            budget=max(
                0,
                getattr(coordinator, "recommendation_provider_call_budget", 12)
                - int(getattr(ranking, "provider_calls", 0)),
            ),
        )
    async with coordinator._unit_of_work() as uow:
        usage = getattr(result, "usage", None)
        await uow.repository.create_audit_log(
            tenant_id,
            actor_user_id=user_id,
            event_type="agent.recommendation_completed",
            entity_type="trip",
            entity_id=trip_id,
            details={
                "status": "verified" if options else "no_verified_sources",
                "request_id": str(recommendation_request_id),
                "pack_id": ranking.pack_id,
                "pack_version": ranking.pack_version,
                "ranking_strategy": ranking.ranking_strategy,
                "ranking_version": ranking.ranking_version,
                "retrieved_count": ranking.retrieved_count,
                "filtered_count": ranking.filtered_count,
                "filter_reasons": ranking.filter_reasons,
                "policy": ranking.policy,
                "policy_version": ranking.policy_version,
                "feature_version": ranking.feature_version,
                "ranking_profile": ranking.ranking_profile,
                "requested_count": ranking.requested_count,
                "returned_count": ranking.returned_count,
                "tier_counts": ranking.tier_counts,
                "provider_calls": ranking.provider_calls,
                "provider_failures": ranking.provider_failures,
                "provider_latency_ms": ranking.provider_latency_ms,
                "provider_cache_hit": ranking.provider_cache_hit,
                "provider_estimated_cost": ranking.provider_estimated_cost,
                "taste_evidence_count": len(taste_evidence),
                "route_calls": route_telemetry["calls"],
                "route_failures": route_telemetry["failures"],
                "verified_route_legs": route_telemetry["verified_legs"],
                **{
                    key: getattr(usage, key)
                    for key in ("input_tokens", "output_tokens", "total_tokens")
                    if type(getattr(usage, key, None)) is int
                },
            },
        )
    budget_unverified = any(fact.kind == "budget" for fact in compiled_facts)
    notice = (
        "Ideas, not bookings. Reserve opens the venue's booking page; check availability "
        "and complete your reservation there. Nothing is booked or added automatically."
        if options
        else "No suitable options verified from current sources. Try a more specific request."
    )
    if not options and ranking.filter_reasons.get("travel_time_unverified"):
        notice = (
            "I couldn't verify travel times within your limit. Share your starting point "
            "and travel mode, or explicitly ask to widen the limit."
        )
    elif not options and ranking.filter_reasons.get("max_travel_minutes"):
        notice = (
            "The checked options exceed your travel-time limit. Try a closer area, "
            "or explicitly ask to widen the limit."
        )
    if budget_unverified:
        notice += (
            " Dollar-budget evidence was not translated to provider price levels; "
            "budget fit remains unverified."
        )
    return {
        "options": options,
        "itinerary": itinerary,
        "recommendation": {
            "request_id": str(recommendation_request_id),
            "pack_id": ranking.pack_id,
            "pack_version": ranking.pack_version,
            "ranking_strategy": ranking.ranking_strategy,
            "ranking_version": ranking.ranking_version,
            "policy": ranking.policy,
            "policy_version": ranking.policy_version,
            "feature_version": ranking.feature_version,
            "ranking_profile": ranking.ranking_profile,
            "retrieved_count": ranking.retrieved_count,
            "filtered_count": ranking.filtered_count,
            "filter_reasons": ranking.filter_reasons,
            "requested_count": ranking.requested_count,
            "returned_count": ranking.returned_count,
            "tier_counts": ranking.tier_counts,
            "provider_calls": ranking.provider_calls,
            "provider_failures": ranking.provider_failures,
            "provider_latency_ms": ranking.provider_latency_ms,
            "provider_cache_hit": ranking.provider_cache_hit,
            "provider_estimated_cost": ranking.provider_estimated_cost,
            "route_calls": route_telemetry["calls"],
            "route_failures": route_telemetry["failures"],
            "verified_route_legs": route_telemetry["verified_legs"],
        },
        "checked_at": datetime.now(UTC).isoformat(),
        "notice": notice,
    }
