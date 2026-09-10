"""Undated, owner-scoped travel inspiration collections."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlsplit
from uuid import UUID, uuid4

from vayca_agent.db.models import VisionBoard, VisionBoardItem
from vayca_agent.db.repositories import TenantScopeError


@dataclass(frozen=True, slots=True)
class VisionBoardCommand:
    """A local-only command understood by the private message intake."""

    action: str
    board_name: str | None = None
    item_text: str | None = None
    source_url: str | None = None


_URL_RE = re.compile(r"https://[^\s<>]+", re.IGNORECASE)


def _command_url(text: str) -> str | None:
    match = _URL_RE.search(text)
    if match is None:
        return None
    return match.group(0).rstrip(".,!?;:)")


def _command_board_name(value: str) -> str | None:
    name = re.sub(r"\s+", " ", value).strip(" .,!?:;\"'")
    name = re.sub(r"^(?:my|the)\s+", "", name, flags=re.IGNORECASE)
    return name or None


def parse_command(text: str) -> VisionBoardCommand | None:
    """Parse bounded board commands without a model call or network fetch."""

    clean = " ".join(text.split()).strip()
    if not clean:
        return None
    create = re.fullmatch(
        r"(?:create|start|make|new)\s+(?:a\s+)?(.+?)\s+vision\s+board[.!]?",
        clean,
        re.IGNORECASE,
    )
    if create:
        return VisionBoardCommand("create", board_name=_command_board_name(create.group(1)))
    show = re.fullmatch(
        r"(?:show|open|list)\s+(?:my\s+)?(.+?)\s+(?:vision\s+board|board)[.!]?",
        clean,
        re.IGNORECASE,
    )
    if show:
        return VisionBoardCommand("show", board_name=_command_board_name(show.group(1)))
    show_what = re.fullmatch(
        r"what(?:'s| is)\s+on\s+(?:my\s+)?(.+?)\s+(?:vision\s+board|board)[!?.,]?",
        clean,
        re.IGNORECASE,
    )
    if show_what:
        return VisionBoardCommand("show", board_name=_command_board_name(show_what.group(1)))
    add = re.fullmatch(
        r"add\s+(.+?)\s+to\s+(?:my\s+)?(.+?)\s+vision\s+board[.!]?",
        clean,
        re.IGNORECASE,
    )
    if add:
        item_text = add.group(1).strip()
        raw_url = _command_url(item_text)
        try:
            source_url = normalize_source_url(raw_url)
        except ValueError:
            source_url = raw_url
        return VisionBoardCommand(
            "add",
            board_name=_command_board_name(add.group(2)),
            item_text=item_text,
            source_url=source_url,
        )
    bare_url = clean.rstrip(".,!?;:)")
    if bare_url == _command_url(clean):
        try:
            normalized = normalize_source_url(bare_url)
        except ValueError:
            return None
        if source_type_for_url(normalized) == "instagram_reel":
            return VisionBoardCommand("add", source_url=normalized)
    return None


def normalize_board_name(value: str) -> str:
    """Create the stable name used for one owner's board uniqueness check."""

    name = " ".join(value.split())
    if not 1 <= len(name) <= 200:
        raise ValueError("board name must be between 1 and 200 characters")
    return name.casefold()


def normalize_source_url(value: str | None) -> str | None:
    """Keep saved links safe, canonical enough for idempotent retries, and unfetched."""

    if value is None or not value.strip():
        return None
    raw = value.strip()
    parsed = urlsplit(raw)
    if (
        parsed.scheme.casefold() != "https"
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
    ):
        raise ValueError("source_url must be an HTTPS URL without credentials")
    if len(raw) > 2048:
        raise ValueError("source_url is too long")
    return parsed._replace(fragment="").geturl().rstrip("/")


def _https_url(value: str | None, field: str) -> str | None:
    if value is None or not value.strip():
        return None
    try:
        normalized = normalize_source_url(value)
    except ValueError as exc:
        raise ValueError(f"{field} must be an HTTPS URL without credentials") from exc
    return normalized


def source_type_for_url(source_url: str | None) -> str:
    if source_url is None:
        return "manual"
    parsed = urlsplit(source_url)
    host = (parsed.hostname or "").casefold().removeprefix("www.")
    segments = {segment.casefold() for segment in parsed.path.split("/") if segment}
    if host in {"instagram.com", "instagr.am"} and segments & {"reel", "reels"}:
        return "instagram_reel"
    return "link"


def _clean(value: str | None, *, field: str, max_length: int) -> str | None:
    if value is None:
        return None
    result = " ".join(value.split())
    if len(result) > max_length:
        raise ValueError(f"{field} is too long")
    return result


async def _owned_board(repo: Any, tenant_id: UUID, user_id: UUID, board_id: UUID) -> VisionBoard:
    board = await repo.get_vision_board(tenant_id, board_id)
    if board is None or board.owner_user_id != user_id:
        raise TenantScopeError("vision board is not available")
    return board


def _item_view(row: VisionBoardItem) -> dict[str, object]:
    return {
        "id": str(row.id),
        "title": row.title,
        "source_url": row.source_url,
        "source_type": row.source_type,
        "location": row.location,
        "note": row.note,
        "preview_image_url": row.preview_image_url,
        "canonical_place_id": str(row.canonical_place_id) if row.canonical_place_id else None,
        "position": row.position,
        "created_at": row.created_at.isoformat(),
        "updated_at": row.updated_at.isoformat(),
    }


def _board_view(board: VisionBoard, items: Sequence[VisionBoardItem]) -> dict[str, object]:
    rendered = [_item_view(item) for item in items]
    destination = board.destination or "Travel inspiration"
    preview = next(
        (item["preview_image_url"] for item in rendered if item["preview_image_url"]),
        None,
    )
    return {
        "board": {
            "id": str(board.id),
            "name": board.name,
            "destination": board.destination,
            "description": board.description,
            "status": board.status,
            "created_at": board.created_at.isoformat(),
            "updated_at": board.updated_at.isoformat(),
        },
        "items": rendered,
        "share_card": {
            "title": board.name,
            "subtitle": f"{destination} · {len(rendered)} saved idea"
            + ("s" if len(rendered) != 1 else ""),
            "preview_image_url": preview,
        },
    }


async def list_boards(
    repo: Any, tenant_id: UUID, user_id: UUID, *, limit: int = 100
) -> list[dict[str, object]]:
    rows = await repo.list_vision_boards(tenant_id, owner_user_id=user_id, limit=limit)
    return [
        {
            "id": str(board.id),
            "name": board.name,
            "destination": board.destination,
            "description": board.description,
            "status": board.status,
            "item_count": count,
            "created_at": board.created_at.isoformat(),
            "updated_at": board.updated_at.isoformat(),
        }
        for board, count in rows
    ]


async def get_board(
    repo: Any, tenant_id: UUID, user_id: UUID, board_id: UUID
) -> dict[str, object]:
    board = await _owned_board(repo, tenant_id, user_id, board_id)
    items = await repo.list_vision_board_items(tenant_id, board.id)
    return _board_view(board, items)


async def create_board(
    repo: Any,
    tenant_id: UUID,
    user_id: UUID,
    *,
    name: str,
    destination: str | None = None,
    description: str = "",
) -> dict[str, object]:
    normalized_name = normalize_board_name(name)
    clean_name = " ".join(name.split())
    existing = await repo.get_vision_board_by_name(tenant_id, user_id, normalized_name)
    if existing is not None:
        raise ValueError("a vision board with that name already exists")
    board = await repo.create_vision_board(
        tenant_id,
        owner_user_id=user_id,
        name=clean_name,
        normalized_name=normalized_name,
        destination=_clean(destination, field="destination", max_length=300),
        description=_clean(description, field="description", max_length=1000) or "",
        board_id=uuid4(),
    )
    return _board_view(board, ())


async def update_board(
    repo: Any,
    tenant_id: UUID,
    user_id: UUID,
    board_id: UUID,
    *,
    name: str | None = None,
    destination: str | None = None,
    description: str | None = None,
    status: str | None = None,
) -> dict[str, object]:
    board = await _owned_board(repo, tenant_id, user_id, board_id)
    if name is not None:
        normalized_name = normalize_board_name(name)
        existing = await repo.get_vision_board_by_name(tenant_id, user_id, normalized_name)
        if existing is not None and existing.id != board.id:
            raise ValueError("a vision board with that name already exists")
        board.name, board.normalized_name = " ".join(name.split()), normalized_name
    if destination is not None:
        board.destination = _clean(destination, field="destination", max_length=300)
    if description is not None:
        board.description = _clean(description, field="description", max_length=1000) or ""
    if status is not None:
        if status not in {"active", "archived"}:
            raise ValueError("status must be active or archived")
        board.status = status
    board.updated_at = datetime.now(UTC)
    await repo.session.flush()
    return await get_board(repo, tenant_id, user_id, board.id)


async def add_item(
    repo: Any,
    tenant_id: UUID,
    user_id: UUID,
    board_id: UUID,
    *,
    title: str | None = None,
    source_url: str | None = None,
    location: str | None = None,
    note: str = "",
    preview_image_url: str | None = None,
    metadata: Mapping[str, object] | None = None,
) -> dict[str, object]:
    board = await _owned_board(repo, tenant_id, user_id, board_id)
    normalized_url = normalize_source_url(source_url)
    clean_title = _clean(title, field="title", max_length=300)
    if not clean_title:
        clean_title = "Saved inspiration"
    row, inserted = await repo.create_vision_board_item(
        tenant_id,
        board_id=board.id,
        title=clean_title,
        source_url=normalized_url,
        source_type=source_type_for_url(normalized_url),
        location=_clean(location, field="location", max_length=500),
        note=_clean(note, field="note", max_length=2000) or "",
        preview_image_url=_https_url(preview_image_url, "preview_image_url"),
        metadata=metadata,
    )
    if inserted:
        board.updated_at = datetime.now(UTC)
        await repo.session.flush()
    result = await get_board(repo, tenant_id, user_id, board.id)
    result["added_item_id"] = str(row.id)
    result["duplicate"] = not inserted
    return result


async def remove_item(
    repo: Any, tenant_id: UUID, user_id: UUID, board_id: UUID, item_id: UUID
) -> dict[str, object]:
    board = await _owned_board(repo, tenant_id, user_id, board_id)
    row = await repo.get_vision_board_item(tenant_id, board.id, item_id)
    if row is None:
        raise TenantScopeError("vision board item is not available")
    await repo.delete_vision_board_item(row)
    board.updated_at = datetime.now(UTC)
    await repo.session.flush()
    return await get_board(repo, tenant_id, user_id, board.id)


__all__ = [
    "VisionBoardCommand",
    "add_item",
    "create_board",
    "get_board",
    "list_boards",
    "normalize_board_name",
    "normalize_source_url",
    "parse_command",
    "remove_item",
    "source_type_for_url",
    "update_board",
]
