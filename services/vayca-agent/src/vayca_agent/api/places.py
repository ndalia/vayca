"""Places intelligence operations scoped by the existing itinerary bearer grant."""

from __future__ import annotations

from typing import Protocol, cast
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import JSONResponse

from vayca_agent.api.dependencies import AppContainer, ApplicationCoordinator, get_container
from vayca_agent.api.itinerary import HEADERS, access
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
    import json
    from pathlib import Path

    from vayca_agent.places.corpus import FSQParquetCorpus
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
                manifest = json.loads(Path(settings.places_corpus_manifest).read_text())
                corpus = FSQParquetCorpus(**manifest)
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
            )
            if corpus_warning:
                telemetry = dict(result.get("telemetry") or {})
                warnings = list(telemetry.get("warnings") or [])
                if corpus_warning not in warnings:
                    warnings.append(corpus_warning)
                telemetry["warnings"] = warnings
                result = {**result, "telemetry": telemetry}
            return JSONResponse(result, headers=HEADERS)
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
            result = await replan_day(uow.repository, tenant_id, user_id, trip_id, data)
            return JSONResponse(result, headers=HEADERS)
    except TenantScopeError as exc:
        raise HTTPException(404, "Plan unavailable", headers=HEADERS) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc), headers=HEADERS) from exc
