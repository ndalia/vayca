"""Private APIs for undated travel inspiration boards."""

from __future__ import annotations

from typing import Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from vayca_agent.api.dependencies import AppContainer, RequestScope, get_container
from vayca_agent.db.repositories import TenantScopeError
from vayca_agent.services import vision_boards

router = APIRouter(prefix="/v1/vision-boards", tags=["vision-boards"])
NO_STORE = {"Cache-Control": "no-store"}


class BoardCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    name: str = Field(min_length=1, max_length=200)
    destination: str | None = Field(default=None, max_length=300)
    description: str = Field(default="", max_length=1000)


class BoardUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    name: str | None = Field(default=None, min_length=1, max_length=200)
    destination: str | None = Field(default=None, max_length=300)
    description: str | None = Field(default=None, max_length=1000)
    status: Literal["active", "archived"] | None = None


class BoardItemCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    title: str | None = Field(default=None, max_length=300)
    source_url: str | None = Field(default=None, max_length=2048)
    location: str | None = Field(default=None, max_length=500)
    note: str = Field(default="", max_length=2000)
    preview_image_url: str | None = Field(default=None, max_length=2048)
    metadata: dict[str, object] = Field(default_factory=dict)


async def private_scope(
    request: Request, active: AppContainer = Depends(get_container)
) -> tuple[AppContainer, RequestScope]:
    # Import at call time to keep the API module independent from the app factory.
    from vayca_agent.main import _authorize

    return active, await _authorize(request, active)


def _coordinator(active: AppContainer) -> Any:
    return getattr(active.coordinator, "coordinator", active.coordinator)


def _error(exc: Exception, status_code: int = 422) -> HTTPException:
    return HTTPException(status_code=status_code, detail=str(exc))


@router.get("")
async def list_boards(
    limit: int = Query(default=100, ge=1, le=100), auth: Any = Depends(private_scope)
) -> JSONResponse:
    active, scope = auth
    coordinator = _coordinator(active)
    async with coordinator._unit_of_work() as uow:
        result = await vision_boards.list_boards(
            uow.repository, scope.tenant_id, scope.user_id, limit=limit
        )
    return JSONResponse({"boards": result}, headers=NO_STORE)


@router.post("")
async def create_board(
    body: BoardCreateRequest, auth: Any = Depends(private_scope)
) -> JSONResponse:
    active, scope = auth
    coordinator = _coordinator(active)
    try:
        async with coordinator._unit_of_work() as uow:
            result = await vision_boards.create_board(
                uow.repository,
                scope.tenant_id,
                scope.user_id,
                name=body.name,
                destination=body.destination,
                description=body.description,
            )
    except ValueError as exc:
        raise _error(exc) from exc
    return JSONResponse(result, status_code=201, headers=NO_STORE)


@router.get("/{board_id}")
async def get_board(board_id: UUID, auth: Any = Depends(private_scope)) -> JSONResponse:
    active, scope = auth
    coordinator = _coordinator(active)
    try:
        async with coordinator._unit_of_work() as uow:
            result = await vision_boards.get_board(
                uow.repository, scope.tenant_id, scope.user_id, board_id
            )
    except TenantScopeError as exc:
        raise _error(exc, 404) from exc
    return JSONResponse(result, headers=NO_STORE)


@router.patch("/{board_id}")
async def update_board(
    board_id: UUID, body: BoardUpdateRequest, auth: Any = Depends(private_scope)
) -> JSONResponse:
    active, scope = auth
    coordinator = _coordinator(active)
    try:
        async with coordinator._unit_of_work() as uow:
            result = await vision_boards.update_board(
                uow.repository,
                scope.tenant_id,
                scope.user_id,
                board_id,
                name=body.name,
                destination=body.destination,
                description=body.description,
                status=body.status,
            )
    except TenantScopeError as exc:
        raise _error(exc, 404) from exc
    except ValueError as exc:
        raise _error(exc) from exc
    return JSONResponse(result, headers=NO_STORE)


@router.post("/{board_id}/items")
async def add_item(
    board_id: UUID, body: BoardItemCreateRequest, auth: Any = Depends(private_scope)
) -> JSONResponse:
    active, scope = auth
    coordinator = _coordinator(active)
    try:
        async with coordinator._unit_of_work() as uow:
            result = await vision_boards.add_item(
                uow.repository,
                scope.tenant_id,
                scope.user_id,
                board_id,
                title=body.title,
                source_url=body.source_url,
                location=body.location,
                note=body.note,
                preview_image_url=body.preview_image_url,
                metadata=body.metadata,
            )
    except TenantScopeError as exc:
        raise _error(exc, 404) from exc
    except ValueError as exc:
        raise _error(exc) from exc
    return JSONResponse(result, status_code=201, headers=NO_STORE)


@router.delete("/{board_id}/items/{item_id}")
async def remove_item(
    board_id: UUID, item_id: UUID, auth: Any = Depends(private_scope)
) -> JSONResponse:
    active, scope = auth
    coordinator = _coordinator(active)
    try:
        async with coordinator._unit_of_work() as uow:
            result = await vision_boards.remove_item(
                uow.repository, scope.tenant_id, scope.user_id, board_id, item_id
            )
    except TenantScopeError as exc:
        raise _error(exc, 404) from exc
    return JSONResponse(result, headers=NO_STORE)


__all__ = ["router"]
