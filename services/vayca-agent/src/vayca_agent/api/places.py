"""Places intelligence operations scoped by the existing itinerary bearer grant."""

from __future__ import annotations

import math
from collections.abc import Mapping
from typing import Any, Protocol, cast
from urllib.parse import urlencode
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import JSONResponse
from sqlalchemy import select

from vayca_agent.api.dependencies import AppContainer, ApplicationCoordinator, get_container
from vayca_agent.api.itinerary import HEADERS, access
from vayca_agent.db.models import DomainEvent
from vayca_agent.db.repositories import Repository, TenantScopeError
from vayca_agent.db.session import UnitOfWork
from vayca_agent.places.request import DayRequest, ReplanRequest
from vayca_agent.places.user_input import (
    InteractionInput,
    ObservationInput,
    TasteInput,
    UserPlaceInput,
    record_interaction,
    record_observation,
    record_taste,
)
from vayca_agent.services.plans import grant_scope

router = APIRouter(prefix="/itinerary/api/places", tags=["places"])


class _PlacesCoordinator(ApplicationCoordinator, Protocol):
    def _unit_of_work(self) -> UnitOfWork: ...


type PlacesScope = tuple[UUID, UUID, UUID]
type PlacesAuth = tuple[_PlacesCoordinator, PlacesScope, str]


async def _authorized_scope(repository: Repository, token: str) -> PlacesScope:
    tenant_id, user_id, trip_id = cast(PlacesScope, await grant_scope(repository, token))
    return tenant_id, user_id, trip_id


def _map_coordinate(metadata: Mapping[str, Any]) -> str | None:
    latitude = metadata.get("latitude")
    longitude = metadata.get("longitude")
    if isinstance(latitude, bool) or isinstance(longitude, bool):
        return None
    try:
        latitude = float(latitude)
        longitude = float(longitude)
    except (TypeError, ValueError):
        return None
    if (
        not math.isfinite(latitude)
        or not math.isfinite(longitude)
        or not -90 <= latitude <= 90
        or not -180 <= longitude <= 180
    ):
        return None
    return f"{latitude:.6f},{longitude:.6f}"


def _with_map_links(result: Mapping[str, Any]) -> dict[str, Any]:
    """Add provider-neutral Google Maps links without exposing a provider key."""

    itinerary = result.get("itinerary")
    if not isinstance(itinerary, Mapping):
        return dict(result)
    visits = itinerary.get("visits")
    if not isinstance(visits, list):
        return dict(result)
    mapped: list[Any] = []
    previous: str | None = None
    for visit in visits:
        if not isinstance(visit, Mapping):
            mapped.append(visit)
            continue
        item = dict(visit)
        metadata = item.get("metadata")
        coordinate = _map_coordinate(metadata) if isinstance(metadata, Mapping) else None
        if coordinate:
            item["map_url"] = "https://www.google.com/maps/search/?" + urlencode(
                {"api": "1", "query": coordinate}
            )
            if previous:
                item["directions_url"] = "https://www.google.com/maps/dir/?" + urlencode(
                    {
                        "api": "1",
                        "origin": previous,
                        "destination": coordinate,
                    }
                )
            previous = coordinate
        mapped.append(item)
    return {**result, "itinerary": {**itinerary, "visits": mapped}}


def _saved_plan_view(row: DomainEvent) -> dict[str, Any]:
    payload = row.payload if isinstance(row.payload, Mapping) else {}
    result = payload.get("result")
    if isinstance(result, Mapping):
        return _with_map_links(result)
    # Generated plan snapshots intentionally omit provider-restricted hours.  Keep
    # retrieval useful while returning only the durable draft fields.
    return _with_map_links(
        {
            "plan_id": str(row.id),
            "itinerary": {"visits": list(payload.get("visits") or [])},
            "telemetry": dict(payload.get("telemetry") or {}),
        }
    )


@router.post("/interactions")
async def interaction(data: InteractionInput, auth: PlacesAuth = Depends(access)) -> JSONResponse:
    coordinator, _, token = auth
    try:
        async with coordinator._unit_of_work() as uow:
            tenant_id, user_id, trip_id = await _authorized_scope(uow.repository, token)
            event = await record_interaction(uow.repository, tenant_id, user_id, trip_id, data)
            return JSONResponse({"event_id": str(event.id)}, headers=HEADERS)
    except TenantScopeError as exc:
        raise HTTPException(404, "Place or trip unavailable", headers=HEADERS) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc), headers=HEADERS) from exc


@router.post("/preferences")
async def preferences(data: TasteInput, auth: PlacesAuth = Depends(access)) -> JSONResponse:
    coordinator, _, token = auth
    try:
        async with coordinator._unit_of_work() as uow:
            tenant_id, user_id, trip_id = await _authorized_scope(uow.repository, token)
            event = await record_taste(uow.repository, tenant_id, user_id, trip_id, data)
            return JSONResponse({"event_id": str(event.id)}, headers=HEADERS)
    except TenantScopeError as exc:
        raise HTTPException(404, "Trip unavailable", headers=HEADERS) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc), headers=HEADERS) from exc


@router.post("/observations")
async def observation(data: ObservationInput, auth: PlacesAuth = Depends(access)) -> JSONResponse:
    coordinator, _, token = auth
    try:
        async with coordinator._unit_of_work() as uow:
            tenant_id, user_id, trip_id = await _authorized_scope(uow.repository, token)
            event = await record_observation(uow.repository, tenant_id, user_id, trip_id, data)
            return JSONResponse({"event_id": str(event.id)}, headers=HEADERS)
    except TenantScopeError as exc:
        raise HTTPException(404, "Place or trip unavailable", headers=HEADERS) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc), headers=HEADERS) from exc


@router.post("")
async def create_place(data: UserPlaceInput, auth: PlacesAuth = Depends(access)) -> JSONResponse:
    from vayca_agent.places.store import PlaceStore

    coordinator, _, token = auth
    try:
        async with coordinator._unit_of_work() as uow:
            tenant_id, user_id, _trip_id = await _authorized_scope(uow.repository, token)
            place_id = await PlaceStore(uow.repository).create_user_place(
                tenant_id, user_id, **data.model_dump()
            )
            return JSONResponse({"vayca_place_id": str(place_id)}, status_code=201, headers=HEADERS)
    except TenantScopeError as exc:
        raise HTTPException(404, "Trip unavailable", headers=HEADERS) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc), headers=HEADERS) from exc


@router.post("/day")
async def day(
    data: DayRequest,
    auth: PlacesAuth = Depends(access),
    active: AppContainer = Depends(get_container),
) -> JSONResponse:
    from vayca_agent.places.corpus import load_corpus_manifest
    from vayca_agent.places.engine import generate_day
    from vayca_agent.places.enrichment import GoogleFieldProvider
    from vayca_agent.places.store import PlaceStoreError

    coordinator, _, token = auth
    settings = active.settings
    provider = None
    corpus = None
    corpus_warning: str | None = None
    try:
        if settings.places_corpus_manifest:
            try:
                corpus = load_corpus_manifest(settings.places_corpus_manifest)
            except (OSError, RuntimeError, TypeError, ValueError):
                # The release is an optional cold source.  Preserve the hot
                # canonical path and expose a stable warning without leaking
                # the configured filesystem path.
                corpus_warning = "cold corpus unavailable; using hot places"
        if settings.places_google_enrichment_enabled:
            if not settings.google_places_api_key:
                raise HTTPException(503, "Places enrichment is not configured", headers=HEADERS)
            provider = GoogleFieldProvider(settings.google_places_api_key.get_secret_value())
        async with coordinator._unit_of_work() as uow:
            tenant_id, user_id, trip_id = await _authorized_scope(uow.repository, token)
            result = await generate_day(
                uow.repository,
                tenant_id,
                user_id,
                trip_id,
                data,
                corpus=corpus,
                provider=provider,
                candidate_limit=settings.places_candidate_limit,
                finalist_limit=settings.places_finalist_limit,
                max_external_calls=settings.places_max_external_calls,
                max_external_cost=settings.places_max_external_cost,
                daily_provider_calls=settings.places_daily_provider_calls,
                daily_provider_cost=settings.places_daily_provider_cost,
                routing_provider=getattr(coordinator, "routing_provider", None),
            )
            if corpus_warning:
                telemetry = dict(result.get("telemetry") or {})
                warnings = list(telemetry.get("warnings") or [])
                if corpus_warning not in warnings:
                    warnings.append(corpus_warning)
                telemetry["warnings"] = warnings
                result = {**result, "telemetry": telemetry}
            return JSONResponse(_with_map_links(result), headers=HEADERS)
    except TenantScopeError as exc:
        raise HTTPException(404, "Trip unavailable", headers=HEADERS) from exc
    except PlaceStoreError as exc:
        raise HTTPException(503, "Places database is unavailable", headers=HEADERS) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc), headers=HEADERS) from exc
    finally:
        if provider:
            await provider.aclose()


@router.post("/replan")
async def replan_places(data: ReplanRequest, auth: PlacesAuth = Depends(access)) -> JSONResponse:
    from vayca_agent.places.engine import replan_day

    coordinator, _, token = auth
    try:
        async with coordinator._unit_of_work() as uow:
            tenant_id, user_id, trip_id = await _authorized_scope(uow.repository, token)
            result = await replan_day(
                uow.repository,
                tenant_id,
                user_id,
                trip_id,
                data,
                routing_provider=getattr(coordinator, "routing_provider", None),
            )
            return JSONResponse(_with_map_links(result), headers=HEADERS)
    except TenantScopeError as exc:
        raise HTTPException(404, "Plan unavailable", headers=HEADERS) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc), headers=HEADERS) from exc


@router.get("/plans/{plan_id}")
async def get_places_plan(plan_id: UUID, auth: PlacesAuth = Depends(access)) -> JSONResponse:
    """Read one generated or replanned draft under the grant's owner and trip."""

    coordinator, _, token = auth
    try:
        async with coordinator._unit_of_work() as uow:
            tenant_id, user_id, trip_id = await _authorized_scope(uow.repository, token)
            saved = await uow.repository.session.scalar(
                select(DomainEvent).where(
                    DomainEvent.id == plan_id,
                    DomainEvent.tenant_id == tenant_id,
                    DomainEvent.actor_user_id == user_id,
                    DomainEvent.aggregate_type == "trip",
                    DomainEvent.aggregate_id == trip_id,
                    DomainEvent.event_type.in_(["places.plan_generated", "places.plan_replanned"]),
                )
            )
            if saved is None:
                raise TenantScopeError("plan unavailable")
            return JSONResponse(_saved_plan_view(saved), headers=HEADERS)
    except TenantScopeError as exc:
        raise HTTPException(404, "Plan unavailable", headers=HEADERS) from exc
