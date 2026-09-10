"""Local-first places → evidence → ranked candidates → validated day → outcomes."""

import asyncio
import json
import math
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

from pydantic import ValidationError
from sqlalchemy import select, text

from vayca_agent.db.models import (
    DomainEvent,
    GraphRelationship,
    GraphRelationshipType,
    Person,
    PlaceExternalIdentity,
    PlaceFactRecord,
    PlaceRecord,
    Preference,
    UserPersonLink,
)
from vayca_agent.db.repositories import Repository, TenantScopeError
from vayca_agent.recommendation.models import FeatureValue
from vayca_agent.recommendation.route import RouteEstimate
from vayca_agent.services.plans import owned_trip

from .constraints import CostEstimate, OpeningHours, Visit, build_day, normalize_hours, replan
from .corpus import PlaceCorpus
from .enrichment import (
    EnrichmentPolicy,
    EnrichmentProvider,
    EnrichmentResult,
    merge_facts,
    normalize_provider_result,
    plan_enrichment,
)
from .facts import FactObservation, resolve_facts
from .features import FriendSignal, SimilarTasteSignal, TasteSignal, build_features, score_features
from .request import DayRequest, ReplanRequest
from .store import PlaceStore, ProviderBudgetExceeded
from .user_input import authorized_place

POLICY = json.loads(Path(__file__).with_name("policy.json").read_text())
_MAX_ROUTE_PROVIDER_CALLS = 100


async def _social_users(
    repo: Repository, tenant_id: UUID, user_id: UUID
) -> tuple[dict[UUID, float], dict[UUID, float]]:
    own_entities = (
        select(Person.graph_entity_id)
        .join(UserPersonLink, UserPersonLink.person_id == Person.id)
        .where(
            Person.tenant_id == tenant_id,
            UserPersonLink.tenant_id == tenant_id,
            UserPersonLink.user_id == user_id,
            UserPersonLink.verified_at.is_not(None),
        )
    )
    rows = (
        await repo.session.execute(
            select(UserPersonLink.user_id, GraphRelationshipType.key, GraphRelationship.strength)
            .select_from(GraphRelationship)
            .join(
                GraphRelationshipType,
                GraphRelationshipType.id == GraphRelationship.relationship_type_id,
            )
            .join(Person, Person.graph_entity_id == GraphRelationship.target_entity_id)
            .join(UserPersonLink, UserPersonLink.person_id == Person.id)
            .where(
                GraphRelationship.tenant_id == tenant_id,
                GraphRelationshipType.tenant_id == tenant_id,
                Person.tenant_id == tenant_id,
                UserPersonLink.tenant_id == tenant_id,
                UserPersonLink.verified_at.is_not(None),
                GraphRelationship.status == "active",
                GraphRelationship.source_entity_id.in_(own_entities),
                GraphRelationshipType.key.in_(["FRIEND_OF", "SIMILAR_TASTE"]),
            )
        )
    ).all()
    return {
        user: float(strength if strength is not None else 1)
        for user, kind, strength in rows
        if kind == "FRIEND_OF"
    }, {
        user: float(strength if strength is not None else 0)
        for user, kind, strength in rows
        if kind == "SIMILAR_TASTE"
    }


async def _candidate_data(
    repo: Repository, tenant_id: UUID, user_id: UUID, rows: Sequence[PlaceRecord], now: datetime
) -> list[dict[str, Any]]:
    ids = [row.id for row in rows]
    facts = (
        await repo.session.scalars(
            select(PlaceFactRecord).where(
                PlaceFactRecord.tenant_id == tenant_id,
                PlaceFactRecord.place_id.in_(ids),
            )
        )
    ).all()
    identities = (
        await repo.session.scalars(
            select(PlaceExternalIdentity).where(
                PlaceExternalIdentity.tenant_id == tenant_id,
                PlaceExternalIdentity.place_id.in_(ids),
                PlaceExternalIdentity.provider == "google_places",
            )
        )
    ).all()
    google_ids = {identity.place_id: identity.provider_place_id for identity in identities}
    candidates = []
    for row in rows:
        observations = []
        private_origin = False
        for fact in facts:
            if fact.place_id != row.id:
                continue
            owner = fact.provenance_json.get("user_id") or fact.provenance_json.get("actor_user_id")
            if (
                fact.fact_type == "place_origin"
                and fact.source == "vayca_user"
                and owner != str(user_id)
            ):
                private_origin = True
            if owner and owner != str(user_id):
                continue
            if (
                fact.ephemeral
                or not fact.durable
                or (fact.valid_from and fact.valid_from > now)
                or (fact.valid_until and fact.valid_until <= now)
            ):
                continue
            observations.append(
                FactObservation(
                    place_id=str(row.id),
                    fact_type=fact.fact_type,
                    value=fact.value_json,
                    source=fact.source,
                    observed_at=fact.observed_at,
                    expires_at=fact.freshness_expires_at,
                    confidence=float(fact.confidence),
                    retain_value=True,
                    provenance={"fact_id": str(fact.id), **fact.provenance_json},
                )
            )
        if private_origin or row.operating_status in {"CLOSED", "PERMANENTLY_CLOSED", "REMOVED"}:
            continue
        if row.latitude is None or row.longitude is None:
            continue
        factset = resolve_facts(observations, place_id=str(row.id), now=now)
        candidates.append(
            {
                "id": str(row.id),
                "place_id": str(row.id),
                "name": row.canonical_name,
                "title": row.canonical_name,
                "latitude": float(row.latitude),
                "longitude": float(row.longitude),
                "categories": row.category_hierarchy or [row.primary_category],
                "category": row.primary_category,
                "google_place_id": google_ids.get(row.id),
                "facts": factset,
            }
        )
    return candidates


def _fact_value(candidate: dict[str, Any], name: str) -> Any:
    fact = candidate["facts"].get(name)
    return fact.value if fact and fact.known else None


def _schedule_candidate(candidate: dict[str, Any], request: DayRequest) -> dict[str, Any]:
    hours = _fact_value(candidate, "opening_hours")
    cost = _fact_value(candidate, "cost_estimate")
    duration = _fact_value(candidate, "expected_duration")
    try:
        normalized = normalize_hours(hours, timezone=request.timezone)
        evidence = candidate["facts"].get("opening_hours")
        if evidence:
            normalized = normalized.model_copy(
                update={
                    "source": evidence.source,
                    "confidence": evidence.confidence,
                    "freshness_expires_at": evidence.expires_at,
                }
            )
        estimate = CostEstimate.model_validate(cost) if isinstance(cost, dict) else None
        minutes = int(duration.get("minutes", 60)) if isinstance(duration, dict) else 60
    except (ValueError, TypeError, ValidationError):
        normalized, estimate, minutes = OpeningHours(timezone=request.timezone), None, 60
    return {
        "place_id": candidate["id"],
        "title": candidate["name"],
        "category": candidate["category"],
        "hours": normalized,
        "cost": estimate,
        "duration_minutes": minutes,
        "metadata": {"latitude": candidate["latitude"], "longitude": candidate["longitude"]},
    }


async def _rank(
    repo: Repository,
    tenant_id: UUID,
    user_id: UUID,
    candidates: list[dict[str, Any]],
    request: DayRequest,
) -> list[dict[str, Any]]:
    preference = await repo.session.scalar(
        select(Preference).where(
            Preference.tenant_id == tenant_id,
            Preference.user_id == user_id,
            Preference.preference_key == "places.taste",
        )
    )
    taste = [
        TasteSignal(attribute=k, value=v)
        for k, v in (preference.value if preference else {}).items()
    ]
    friends, similar = await _social_users(repo, tenant_id, user_id)
    events = (
        await repo.session.scalars(
            select(DomainEvent)
            .where(
                DomainEvent.tenant_id == tenant_id,
                DomainEvent.event_type == "places.interaction",
                DomainEvent.aggregate_id.in_([UUID(c["id"]) for c in candidates]),
                DomainEvent.actor_user_id.in_([user_id, *friends, *similar]),
            )
            .order_by(DomainEvent.created_at.desc())
            .limit(5000)
        )
    ).all()
    own: dict[str, list[float]] = {}
    friend_signals: list[FriendSignal] = []
    similar_signals: list[SimilarTasteSignal] = []
    for event in events:
        kind = event.payload.get("event_type")
        value = POLICY["outcome_values"].get(kind)
        if value is None:
            continue
        place_id = str(event.aggregate_id)
        if event.actor_user_id == user_id:
            own.setdefault(place_id, []).append(value)
        elif event.payload.get("visibility") == "friends" and event.actor_user_id in friends:
            friend_signals.append(
                FriendSignal(
                    place_id=place_id,
                    interaction=kind,
                    shared=True,
                    relationship_strength=friends[event.actor_user_id],
                    source_user_id=str(event.actor_user_id),
                )
            )
            if event.actor_user_id in similar:
                similar_signals.append(
                    SimilarTasteSignal(
                        place_id=place_id,
                        score=(value * similar[event.actor_user_id] + 1) / 2,
                        evidence_count=1,
                    )
                )
    ranked = []
    for candidate in candidates:
        candidate["rating"] = _fact_value(candidate, "rating")
        candidate["review_count"] = _fact_value(candidate, "review_count")
        cost = _fact_value(candidate, "cost_estimate")
        if isinstance(cost, dict):
            candidate["expected_cost"] = cost.get("expected_cost")
        features = build_features(
            candidate,
            request,
            taste_signals=taste,
            friend_signals=friend_signals,
            similar_signals=similar_signals,
            facts=candidate["facts"],
        )
        values = own.get(candidate["id"], [])
        if values:
            features.append(
                FeatureValue(
                    name="personal_outcome",
                    normalized_value=(sum(values) / len(values) + 1) / 2,
                    explanation=f"{len(values)} personal place outcomes",
                )
            )
        score, contributions = score_features(features, weights=POLICY["weights"])
        candidate["score"] = score
        candidate["contributions"] = [item.model_dump(mode="json") for item in contributions]
        ranked.append(candidate)
    return sorted(ranked, key=lambda c: (-c["score"], c["id"]))


async def _travel(
    repo: Repository,
    tenant_id: UUID,
    ids: list[str],
    request: DayRequest,
    *,
    routing_provider=None,
    telemetry: dict[str, Any] | None = None,
) -> dict[tuple[str, str], RouteEstimate]:
    # ponytail: O(n²) finalist matrix; use sparse route edges if finalist limits grow.
    point = "ST_SetSRID(ST_MakePoint({a}.longitude::float8,{a}.latitude::float8),4326)::geography"
    origin = "ST_SetSRID(ST_MakePoint(:lon,:lat),4326)::geography"
    sql = f"""SELECT a.id, b.id, ST_Distance({point.format(a="a")},{point.format(a="b")}) AS meters
        FROM places a CROSS JOIN places b WHERE a.tenant_id=:tenant AND b.tenant_id=:tenant
        AND a.id=ANY(:ids) AND b.id=ANY(:ids)"""
    parameters = {
        "tenant": tenant_id,
        "ids": [UUID(value) for value in ids],
        "lat": request.latitude,
        "lon": request.longitude,
    }
    matrix = {}
    for a, b, meters in (await repo.session.execute(text(sql), parameters)).all():
        matrix[(str(a), str(b))] = _distance_route(
            str(a),
            str(b),
            float(meters),
            travel_mode=request.travel_mode,
        )
    starts = (
        await repo.session.execute(
            text(
                f"SELECT a.id, a.latitude, a.longitude, "
                f"ST_Distance({point.format(a='a')},{origin}) "
                "FROM places a WHERE a.tenant_id=:tenant AND a.id=ANY(:ids)"
            ),
            parameters,
        )
    ).all()
    locations = {"origin": _coordinate_label(request.latitude, request.longitude)}
    for place, latitude, longitude, meters in starts:
        place_id = str(place)
        locations[place_id] = _coordinate_label(float(latitude), float(longitude))
        matrix[("origin", place_id)] = _distance_route(
            "origin",
            place_id,
            float(meters),
            travel_mode=request.travel_mode,
        )

    provider_calls = 0
    provider_failures = 0
    if getattr(routing_provider, "verified", False) is True:
        for key in tuple(matrix):
            if key[0] == key[1]:
                continue
            if provider_calls >= _MAX_ROUTE_PROVIDER_CALLS:
                break
            provider_calls += 1
            try:
                route = await routing_provider.route(
                    locations[key[0]],
                    locations[key[1]],
                    travel_mode=request.travel_mode,
                )
                if getattr(route, "verified", False) is not True:
                    raise ValueError("route provider returned unverified travel time")
                matrix[key] = RouteEstimate(
                    origin=locations[key[0]],
                    destination=locations[key[1]],
                    travel_mode=request.travel_mode,
                    duration_minutes=route.duration_minutes,
                    distance_km=route.distance_km,
                    source=getattr(route, "source", None) or routing_provider.name,
                    verified=True,
                )
            except Exception:
                # The deterministic distance result remains available and is explicitly unverified.
                provider_failures += 1
                continue
    if telemetry is not None:
        route_estimates = _travel_estimates(matrix)
        telemetry.update(
            {
                "travel_time_provider_calls": provider_calls,
                "travel_time_provider_failures": provider_failures,
                "travel_time_fallback_legs": sum(
                    not estimate.verified for estimate in route_estimates
                ),
                "travel_time_provider_budget_exhausted": provider_calls
                >= _MAX_ROUTE_PROVIDER_CALLS,
            }
        )
    return matrix


def _coordinate_label(latitude: float, longitude: float) -> str:
    return f"{latitude:.6f},{longitude:.6f}"


def _distance_route(
    origin: str, destination: str, meters: float, *, travel_mode: str
) -> RouteEstimate:
    return RouteEstimate(
        origin=origin,
        destination=destination,
        travel_mode=travel_mode,
        duration_minutes=math.ceil(
            meters * POLICY["walking_distance_multiplier"] / POLICY["walking_meters_per_minute"]
        ),
        distance_km=meters / 1_000,
        source="postgis_distance",
        verified=False,
    )


def _route_minutes(
    matrix: dict[tuple[str, str], RouteEstimate],
    previous: Visit | DayRequest | Mapping[str, Any],
    candidate: Mapping[str, Any],
) -> int:
    if isinstance(previous, DayRequest):
        previous_id = "origin"
    elif isinstance(previous, Visit):
        previous_id = previous.place_id
    else:
        previous_id = str(previous["place_id"])
    estimate = matrix[(previous_id, str(candidate["place_id"]))]
    if isinstance(candidate, dict):
        candidate.setdefault("metadata", {}).update(
            {
                "travel_time_source": estimate.source,
                "travel_time_verified": estimate.verified,
                "travel_mode": estimate.travel_mode,
                "travel_distance_km": estimate.distance_km,
            }
        )
    return math.ceil(estimate.duration_minutes)


def _travel_estimates(
    matrix: dict[tuple[str, str], RouteEstimate],
) -> tuple[RouteEstimate, ...]:
    return tuple(
        estimate
        for (origin_id, destination_id), estimate in matrix.items()
        if origin_id != destination_id
    )


def _travel_time_verified(matrix: dict[tuple[str, str], RouteEstimate]) -> bool:
    estimates = _travel_estimates(matrix)
    return bool(estimates) and all(estimate.verified for estimate in estimates)


def _travel_time_source(matrix: dict[tuple[str, str], RouteEstimate], routing_provider) -> str:
    estimates = _travel_estimates(matrix)
    if (
        estimates
        and all(estimate.verified for estimate in estimates)
        and getattr(routing_provider, "verified", False) is True
    ):
        return routing_provider.name
    sources = {estimate.source for estimate in estimates}
    return "mixed" if len(sources) > 1 else next(iter(sources), "postgis_distance")


def _event(
    repo: Repository,
    scope: tuple[UUID, UUID, UUID],
    plan_id: UUID,
    place_id: str,
    kind: str,
    context: dict[str, Any],
) -> None:
    tenant_id, user_id, trip_id = scope
    repo.session.add(
        DomainEvent(
            tenant_id=tenant_id,
            actor_user_id=user_id,
            aggregate_type="place",
            aggregate_id=UUID(place_id),
            event_type="places.interaction",
            idempotency_key=f"places-run:{plan_id}:{place_id}:{kind}",
            payload={
                "trip_id": str(trip_id),
                "event_type": kind,
                "occurred_at": datetime.now(UTC).isoformat(),
                "visibility": "private",
                "context": {
                    "plan_id": str(plan_id),
                    "feature_version": POLICY["version"],
                    **context,
                },
            },
            processing_status="completed",
        )
    )


async def generate_day(
    repo: Repository,
    tenant_id: UUID,
    user_id: UUID,
    trip_id: UUID,
    request: DayRequest,
    *,
    corpus: PlaceCorpus | None = None,
    provider: EnrichmentProvider | None = None,
    candidate_limit: int = 100,
    finalist_limit: int = 8,
    max_external_calls: int = 2,
    max_external_cost: float = 0.05,
    daily_provider_calls: int = 20,
    daily_provider_cost: float = 1.0,
    routing_provider=None,
) -> dict[str, Any]:
    trip = await owned_trip(repo, tenant_id, user_id, trip_id)
    if not trip.starts_on <= request.day <= trip.ends_on:
        raise ValueError("requested day is outside this trip")
    now = datetime.now(UTC)
    store = PlaceStore(repo)
    rows = await store.query_radius(
        tenant_id, request.latitude, request.longitude, request.radius_m, limit=candidate_limit
    )
    telemetry: dict[str, Any] = {
        "hot_db_candidates": len(rows),
        "cold_corpus_candidates": 0,
        "places_materialized": 0,
        "external_enrichment_calls": 0,
        "provider_cost": 0.0,
        "provider_calls": [],
        "provider_budget_exhausted": False,
        "warnings": [],
    }
    if corpus is not None and len(rows) < candidate_limit:
        try:
            cold = await asyncio.to_thread(
                corpus.query_radius,
                request.latitude,
                request.longitude,
                request.radius_m,
                limit=candidate_limit - len(rows),
            )
        except (OSError, RuntimeError, ValueError):
            cold = []
            telemetry["warnings"].append("cold corpus unavailable; using hot places")
        telemetry["cold_corpus_candidates"] = len(cold)
        existing = {row.id for row in rows}
        for item in cold:
            if request.categories and not any(
                category in item.categories for category in request.categories
            ):
                continue
            place_id = await store.materialize_corpus_place(tenant_id, item)
            if place_id not in existing:
                materialized = await store.get_place(tenant_id, place_id)
                if materialized is None:
                    raise RuntimeError("materialized place is missing")
                rows.append(materialized)
                existing.add(place_id)
                telemetry["places_materialized"] += 1
    candidates = await _candidate_data(repo, tenant_id, user_id, rows, now)
    candidates = [
        c
        for c in candidates
        if not request.categories or set(request.categories) & set(c["categories"])
    ]
    ranked = await _rank(repo, tenant_id, user_id, candidates, request)
    finalists = ranked[:finalist_limit]
    telemetry["places_retrieved_locally"] = len(rows)
    telemetry["candidate_count_before_external_enrichment"] = len(ranked)
    telemetry["finalist_count"] = len(finalists)
    telemetry["facts_contradicted"] = sum(len(c["facts"].contradictions) for c in ranked)
    if provider is not None:
        policy = EnrichmentPolicy(
            enabled=True,
            max_calls=max_external_calls,
            max_cost=max_external_cost,
            cost_per_call=POLICY["google_cost_reservation_per_call"],
            finalist_limit=finalist_limit,
        )
        plan = plan_enrichment(finalists, ["opening_hours"], policy)
        telemetry["provider_daily_budget"] = {
            "provider": policy.provider,
            "usage_date": now.astimezone(ZoneInfo(request.timezone)).date().isoformat(),
            "max_calls": daily_provider_calls,
            "max_cost": daily_provider_cost,
            "requested_calls": len(plan.requests),
            "requested_cost": len(plan.requests) * policy.cost_per_call,
        }
        try:
            reservation = await store.reserve_provider_budget(
                tenant_id,
                user_id,
                provider=policy.provider,
                usage_date=now.astimezone(ZoneInfo(request.timezone)).date(),
                calls=len(plan.requests),
                cost_usd=Decimal(str(len(plan.requests) * policy.cost_per_call)),
                max_calls=daily_provider_calls,
                max_cost_usd=daily_provider_cost,
            )
        except ProviderBudgetExceeded:
            telemetry["provider_budget_exhausted"] = True
            telemetry["warnings"].append("daily provider budget exhausted; using local evidence")
        else:
            if reservation is not None:
                telemetry["provider_daily_budget"].update(
                    {
                        "reserved_calls": reservation.reserved_calls,
                        "reserved_cost": float(reservation.reserved_cost_usd),
                    }
                )
            for call in plan.requests:
                telemetry["external_enrichment_calls"] += 1
                telemetry["provider_cost"] += policy.cost_per_call
                call_log = {
                    "provider": call.provider,
                    "stage": "FINALIST",
                    "fields_requested": call.fields,
                    "place_id": call.place_id,
                    "cache_hit": False,
                    "reason": "missing decision-critical facts",
                }
                telemetry["provider_calls"].append(call_log)
                try:
                    raw = await provider.enrich(call)
                    result = (
                        raw
                        if isinstance(raw, EnrichmentResult)
                        else normalize_provider_result(call, raw, now=now)
                    )
                    candidate = next(c for c in finalists if c["id"] == call.place_id)
                    candidate["facts"] = merge_facts(candidate["facts"], result, now=now)
                    call_log["status"] = "ok"
                except Exception:
                    call_log["status"] = "failed"
                    telemetry["warnings"].append("optional provider failed; using local evidence")
    schedulable = []
    for candidate in finalists:
        if "vegetarian" in request.dietary_requirements and any(
            term in candidate["category"].lower()
            for term in ("food", "restaurant", "dining", "cafe", "coffee")
        ):
            dietary = _fact_value(candidate, "dietary")
            if not isinstance(dietary, dict) or dietary.get("vegetarian") is not True:
                continue
        schedulable.append(_schedule_candidate(candidate, request))
    matrix = await _travel(
        repo,
        tenant_id,
        [c["id"] for c in finalists],
        request,
        routing_provider=routing_provider,
        telemetry=telemetry,
    )
    for candidate in schedulable:
        candidate["travel_minutes"] = _route_minutes(matrix, request, candidate)
    telemetry.update(
        {
            "travel_time_source": _travel_time_source(matrix, routing_provider),
            "travel_time_verified": _travel_time_verified(matrix),
            "travel_mode": request.travel_mode,
        }
    )
    itinerary = build_day(
        schedulable,
        request.day,
        start_at=request.start_at,
        end_at=request.end_at,
        budget=request.budget,
        max_stops=request.max_stops,
        max_travel_minutes=request.max_travel_minutes,
        safety_buffer_minutes=request.safety_buffer_minutes,
        travel_minutes=lambda previous, candidate: _route_minutes(matrix, previous, candidate),
    )
    telemetry["candidate_count_after_external_enrichment"] = len(itinerary.visits)
    telemetry["recommendations_without_paid_enrichment"] = int(
        telemetry["external_enrichment_calls"] == 0
    )
    telemetry["recommendations_shown"] = len(itinerary.visits)
    selected_count = len(itinerary.visits)
    telemetry["external_calls_per_final_recommendation"] = (
        telemetry["external_enrichment_calls"] / selected_count if selected_count else None
    )
    telemetry["estimated_cost_per_successful_recommendation"] = (
        telemetry["provider_cost"] / selected_count if selected_count else None
    )
    telemetry["hours_confidence_failures"] = sum(
        not bool(c["facts"].get("opening_hours") and c["facts"].get("opening_hours").known)
        for c in finalists
    )
    plan_id = uuid4()
    scope = tenant_id, user_id, trip_id
    for position, candidate in enumerate(ranked):
        _event(repo, scope, plan_id, candidate["id"], "candidate_retrieved", {})
        _event(
            repo,
            scope,
            plan_id,
            candidate["id"],
            "candidate_ranked",
            {
                "rank_position": position + 1,
                "score": candidate["score"],
                "contributions": candidate["contributions"],
            },
        )
    for position, visit in enumerate(itinerary.visits):
        _event(
            repo,
            scope,
            plan_id,
            visit.place_id,
            "recommendation_shown",
            {"sequence": position, "candidate_set": [c["id"] for c in finalists]},
        )
    # Provider-restricted hours never enter the durable plan snapshot.
    snapshot = {
        "request": request.model_dump(mode="json"),
        "visits": [v.model_dump(mode="json", exclude={"hours"}) for v in itinerary.visits],
        "candidate_ids": [c["id"] for c in finalists],
        "telemetry": telemetry,
        "version": POLICY["version"],
    }
    repo.session.add(
        DomainEvent(
            id=plan_id,
            tenant_id=tenant_id,
            actor_user_id=user_id,
            aggregate_type="trip",
            aggregate_id=trip_id,
            event_type="places.plan_generated",
            payload=snapshot,
            processing_status="completed",
        )
    )
    await repo.session.flush()
    return {
        "plan_id": str(plan_id),
        "itinerary": itinerary.model_dump(mode="json"),
        "telemetry": telemetry,
        "ranked": [
            {
                "place_id": c["id"],
                "name": c["name"],
                "score": c["score"],
                "contributions": c["contributions"],
                "facts": {
                    name: {
                        "source": fact.source,
                        "known": fact.known,
                        "confidence": fact.confidence,
                    }
                    for name, fact in c["facts"].facts.items()
                },
            }
            for c in ranked
        ],
        "attribution": "Google Maps" if telemetry["external_enrichment_calls"] else None,
    }


async def replan_day(
    repo: Repository,
    tenant_id: UUID,
    user_id: UUID,
    trip_id: UUID,
    request: ReplanRequest,
    *,
    routing_provider=None,
) -> dict[str, Any]:
    await owned_trip(repo, tenant_id, user_id, trip_id)
    saved = await repo.session.scalar(
        select(DomainEvent)
        .where(
            DomainEvent.id == request.plan_id,
            DomainEvent.tenant_id == tenant_id,
            DomainEvent.actor_user_id == user_id,
            DomainEvent.aggregate_id == trip_id,
            DomainEvent.event_type.in_(["places.plan_generated", "places.plan_replanned"]),
        )
        .with_for_update()
    )
    if saved is None:
        raise TenantScopeError("plan unavailable")
    key = f"places-replan:{user_id}:{request.idempotency_key}"
    replay = await repo.session.scalar(
        select(DomainEvent).where(
            DomainEvent.tenant_id == tenant_id, DomainEvent.idempotency_key == key
        )
    )
    if replay:
        if replay.payload["replan_request"] != request.model_dump(mode="json"):
            raise ValueError("idempotency key already used for another replan")
        return replay.payload["result"]
    day = DayRequest.model_validate(saved.payload["request"])
    if (
        request.now.astimezone(ZoneInfo(day.timezone)).date() != day.day
        or not day.start_at <= request.now < day.end_at
    ):
        raise ValueError("replan time must be inside the planned day")
    rows = []
    for place_id in saved.payload["candidate_ids"]:
        rows.append(await authorized_place(repo, tenant_id, user_id, UUID(place_id)))
    candidates = await _candidate_data(repo, tenant_id, user_id, rows, datetime.now(UTC))
    schedules = [_schedule_candidate(c, day) for c in candidates]
    by_id = {c["place_id"]: c for c in schedules}
    visits = [
        Visit.model_validate({**v, "hours": by_id.get(v["place_id"], {}).get("hours")})
        for v in saved.payload["visits"]
    ]
    previous = [v for v in visits if v.arrival_at <= request.now]
    origin = day
    if previous:
        latest = max(previous, key=lambda v: v.arrival_at)
        if "latitude" in latest.metadata and "longitude" in latest.metadata:
            origin = day.model_copy(
                update={
                    "latitude": latest.metadata["latitude"],
                    "longitude": latest.metadata["longitude"],
                }
            )
    route_telemetry: dict[str, Any] = {}
    matrix = await _travel(
        repo,
        tenant_id,
        [c["id"] for c in candidates],
        origin,
        routing_provider=routing_provider,
        telemetry=route_telemetry,
    )
    for candidate in schedules:
        candidate["travel_minutes"] = _route_minutes(matrix, origin, candidate)
    cumulative_spend = (
        Decimal(saved.payload.get("actual_extra_spend", "0")) + request.unexpected_spend
    )
    result = replan(
        visits,
        schedules,
        now=request.now,
        day_end=day.end_at,
        budget=day.budget,
        unexpected_spend=cumulative_spend,
        tired=request.tired,
        max_travel_minutes=min(day.max_travel_minutes, 10)
        if request.tired
        else day.max_travel_minutes,
        safety_buffer_minutes=day.safety_buffer_minutes,
        travel_minutes=lambda previous, candidate: _route_minutes(matrix, previous, candidate),
    )
    new_id = uuid4()
    output = {
        "plan_id": str(new_id),
        "itinerary": result.model_dump(mode="json"),
        "telemetry": {
            "external_enrichment_calls": 0,
            "travel_time_source": _travel_time_source(matrix, routing_provider),
            "travel_time_verified": _travel_time_verified(matrix),
            "travel_mode": day.travel_mode,
            **route_telemetry,
        },
    }
    payload = {
        **saved.payload,
        "visits": [v.model_dump(mode="json", exclude={"hours"}) for v in result.visits],
        "replan_request": request.model_dump(mode="json"),
        "actual_extra_spend": str(cumulative_spend),
        "result": output,
    }
    # Only locally resolved facts are present on this no-provider replan.
    repo.session.add(
        DomainEvent(
            id=new_id,
            tenant_id=tenant_id,
            actor_user_id=user_id,
            aggregate_type="trip",
            aggregate_id=trip_id,
            event_type="places.plan_replanned",
            idempotency_key=key,
            payload=payload,
            processing_status="completed",
        )
    )
    for place_id in set(result.removed_place_ids) & {v.place_id for v in visits}:
        _event(
            repo,
            (tenant_id, user_id, trip_id),
            new_id,
            place_id,
            "replanned_away",
            {"previous_plan_id": str(saved.id), "unexpected_spend": str(request.unexpected_spend)},
        )
    for place_id in {v.place_id for v in result.visits} & {v.place_id for v in visits}:
        _event(
            repo,
            (tenant_id, user_id, trip_id),
            new_id,
            place_id,
            "itinerary_retained",
            {"previous_plan_id": str(saved.id)},
        )
    await repo.session.flush()
    return output
