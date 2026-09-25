"""Undated, owner-scoped travel inspiration collections."""

from __future__ import annotations

import logging
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlsplit
from uuid import UUID, uuid4

from vayca_agent.db.models import VisionBoard, VisionBoardItem
from vayca_agent.db.repositories import TenantScopeError
from vayca_agent.domain.enums import Channel
from vayca_agent.domain.messages import MessageAttachment

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class VisionBoardCommand:
    """A local-only command understood by the private message intake."""

    action: str
    board_name: str | None = None
    item_text: str | None = None
    source_url: str | None = None


_URL_RE = re.compile(r"https://[^\s<>]+", re.IGNORECASE)
_BOARD_MARKER_RE = re.compile(
    r"\b(?:vision\s+boards?|boards?|collections?|inspiration|inspo|ideas?|"
    r"bucket\s+lists?|finds?|favorites?)\b",
    re.IGNORECASE,
)
_SAVE_RE = re.compile(
    r"\b(?:add|save|keep|remember|bookmark|collect|curate|hold\s+onto)\b", re.IGNORECASE
)
_FUTURE_RE = re.compile(
    r"\b(?:future|later|someday|one\s+day|when\s+i\s+go|for\s+now|no\s+dates?|"
    r"not\s+sure\s+when|inspiration|inspo|ideas?|bucket\s+list)\b",
    re.IGNORECASE,
)
_INSPIRATION_RE = re.compile(
    r"\b(?:future|later|someday|one\s+day|when\s+i\s+go|for\s+now|no\s+dates?|"
    r"not\s+sure\s+when|inspiration|inspo|ideas?|bucket\s+list)\b",
    re.IGNORECASE,
)
_BOOKED_RE = re.compile(
    r"\b(?:booked|booking|reservation|reserved|confirmed|flight|hotel|tickets?)\b",
    re.IGNORECASE,
)
_DATE_RE = re.compile(
    r"\b(?:20\d{2}-\d{2}-\d{2}|(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)"
    r"[a-z]*\.?\s+\d{1,2}|\d{1,2}[/-]\d{1,2}(?:[/-]\d{2,4})?)\b",
    re.IGNORECASE,
)
_AMBIGUOUS_PLAN_RE = re.compile(
    r"\b(?:something|anything|a\s+few\s+things|somewhere)\s+to\s+plan\b"
    r"|\b(?:plan|planning)\s+(?:something|anything)\b"
    r"|\b(?:can|could|would)\s+(?:you|we)\s+plan\s+something\b",
    re.IGNORECASE,
)


def _command_url(text: str) -> str | None:
    match = _URL_RE.search(text)
    if match is None:
        return None
    return match.group(0).rstrip(".,!?;:)")


def _command_board_name(value: str) -> str | None:
    name = re.sub(r"\s+", " ", value).strip(" .,!?:;\"'")
    name = re.sub(r"^(?:my|the)\s+", "", name, flags=re.IGNORECASE)
    return name or None


def _natural_board_name(text: str) -> str | None:
    """Extract a destination only when the surrounding language names one."""

    patterns = (
        r"\b(?:to|for|in|around|about)\s+(?:my|a|an|the)\s+"
        r"(?P<name>[A-Za-z][A-Za-z &'’-]*?)(?:\s+(?:vision\s+)?board|\s+"
        r"(?:ideas?|inspo|inspiration|finds?|favorites?))\b",
        r"\b(?:future\s+|next\s+|upcoming\s+)?(?:trip|travel|holiday|vacation)\s+"
        r"(?:to|in)\s+(?P<name>[A-Za-z][^,.!?;]*?)(?=\s+"
        r"(?:later|someday|one\s+day|next\s+year|next\s+month|and|but)\b|[.!?,;]|$)",
        r"\b(?:vision\s+board|board|collection|ideas?|inspo|inspiration)\s+"
        r"(?:for|about|in)\s+(?P<name>(?!(?:later|someday|now|the\s+future)\b)"
        r"[A-Za-z][^,.!?;]*?)(?=\s+"
        r"(?:later|someday|for\s+now|in\s+the\s+future)\b|[.!?,;]|$)",
        r"\b(?:for|in|around|about)\s+(?:my|a|an|the)\s+"
        r"(?P<name>[A-Za-z][^,.!?;]*?)(?=\s+(?:trip|ideas?|inspo|inspiration|"
        r"board|collection|and|but|then|so|later|someday|for\s+now|to\s+come)\b|"
        r"[.!?,;]|$)",
        r"\b(?:for|in|around|about)\s+(?P<name>(?!(?:later|someday|now|the\s+future)\b)"
        r"[A-Za-z][^,.!?;]*?)(?=\s+"
        r"(?:trip|ideas?|inspo|inspiration|board|collection|and|but|then|so|later|"
        r"someday|for\s+now|to\s+come)\b|[.!?,;]|$)",
        r"\b(?:my|a|an|the)\s+(?P<name>[A-Za-z][^,.!?;]*?)\s+"
        r"(?:vision\s+board|board|collection|ideas?|inspo|inspiration)\b",
        r"\b(?:some|a\s+few|lots\s+of|any|my|our)\s+(?P<name>[A-Za-z][^,.!?;]*?)\s+"
        r"(?:ideas?|inspo|inspiration|places?|spots?|finds?|favorites?)\b",
        r"\b(?:keep|save|collect|curate)\s+(?:some|a\s+few|lots\s+of|my|our)?\s*"
        r"(?P<name>[A-Za-z][^,.!?;]*?)\s+(?:ideas?|inspo|inspiration|finds?|favorites?)\b",
    )
    ignored = {
        "this",
        "that",
        "something",
        "anything",
        "things",
        "thing",
        "somewhere",
        "there",
        "here",
        "the future",
        "future",
        "me",
        "you",
        "us",
        "myself",
        "memory",
        "preference",
        "preferences",
    }
    for pattern in patterns:
        match = re.search(pattern, text, re.IGNORECASE)
        if match is None:
            continue
        name = _command_board_name(match.group("name"))
        if not name or name.casefold() in ignored:
            continue
        name = re.sub(
            r"\s+(?:for|to|in)\s+(?:later|now|the future|someday)\b.*$",
            "",
            name,
            flags=re.I,
        ).strip(" ,")
        name = re.sub(r"\s+(?:for|to|in|and|but)$", "", name, flags=re.I).strip(" ,")
        if name and name.casefold() not in ignored:
            return name
    return None


def _natural_item_text(text: str, board_name: str | None) -> str | None:
    """Keep the user's description while removing routing language."""

    value = _URL_RE.sub("", text).strip(" :,-")
    if board_name:
        value = re.sub(
            r"\b(?:for|in|about|around|to)\s+(?:my|a|an|the)?\s*"
            + re.escape(board_name)
            + r"(?:\s+(?:vision\s+)?board|\s+(?:ideas?|inspo|inspiration|"
            r"places?|spots?|finds?|favorites?))?\b",
            " ",
            value,
            flags=re.IGNORECASE,
        )
        value = re.sub(
            r"\b(?:some|a\s+few|lots\s+of|my|our)?\s*"
            + re.escape(board_name)
            + r"(?=\s+(?:ideas?|inspo|inspiration|places?|spots?|finds?|favorites?|"
            r"board|collection)\b)",
            "",
            value,
            flags=re.IGNORECASE,
        )
    value = re.sub(
        r"\b(?:for|to)\s+(?:my|a|an|the)?\s*(?:future\s+)?"
        r"(?:trip|travel|holiday|vacation)\b",
        " ",
        value,
        flags=re.IGNORECASE,
    )
    value = re.sub(
        r"^(?:please\s+)?(?:add|save|keep|remember|bookmark|collect|curate|hold\s+onto)\s+",
        "",
        value,
        flags=re.IGNORECASE,
    )
    value = re.sub(
        r"^(?:(?:i|we)(?:'d|’d)?\s+(?:would\s+like|would\s+love|like|love|want|plan)\s+to|"
        r"(?:can|could|would)\s+you)\s+",
        "",
        value,
        flags=re.IGNORECASE,
    )
    value = re.sub(
        r"^(?:please\s+)?(?:add|save|keep|remember|bookmark|collect|curate|hold\s+onto)\s+",
        "",
        value,
        flags=re.IGNORECASE,
    )
    value = re.sub(
        r"\s+(?:future\s+)?(?:ideas?|inspo|inspiration|places?|spots?|finds?|favorites?|"
        r"board|collection)\s*$",
        "",
        value,
        flags=re.IGNORECASE,
    )
    value = re.sub(
        r"\s+(?:and|but|then|so)\s+(?:(?:i|we)(?:'m|’m|\s+am)?\s+)?"
        r"(?:want|would\s+like|would\s+love|plan|save|keep|remember)\b.*$",
        "",
        value,
        flags=re.IGNORECASE,
    )
    value = re.sub(
        r"[,;]?\s*(?:add|save|keep|remember|bookmark)\s+(?:this|that|it)\b.*$",
        "",
        value,
        flags=re.IGNORECASE,
    )
    value = re.sub(
        r"\s+(?:for\s+)?(?:later|someday|one\s+day|for\s+now)\b.*$",
        "",
        value,
        flags=re.I,
    )
    value = re.sub(
        r"\s+(?:for\s+)?(?:future\s+)?(?:inspiration|inspo|ideas?)\b.*$",
        "",
        value,
        flags=re.I,
    )
    value = re.sub(
        r"\b(this|that|it)\s+(?:future\s+)?(?:trip|idea|ideas|inspo|inspiration)\b",
        r"\1",
        value,
        flags=re.IGNORECASE,
    )
    value = re.sub(r"\b(this|that|it)\s+(?:somewhere|there|here)\b", r"\1", value, flags=re.I)
    value = re.sub(r"\s+(?:for|to)$", "", value, flags=re.I)
    value = " ".join(value.split()).strip(" :,-.!?")
    if value.casefold() in {
        "this",
        "that",
        "it",
        "ideas",
        "inspo",
        "inspiration",
        "places",
        "spots",
        "finds",
        "favorites",
        "board",
        "collection",
        "some",
    }:
        return None
    return value or None


def _natural_command(text: str) -> VisionBoardCommand | None:
    """Recognize high-signal conversational board language without a model call."""

    board_name = _natural_board_name(text)
    has_marker = bool(_BOARD_MARKER_RE.search(text))
    has_save = bool(_SAVE_RE.search(text))
    has_future = bool(_FUTURE_RE.search(text))
    source_url = _command_url(text)

    if re.search(
        r"\b(?:show|open|pull\s+up|see)\b.*\b(?:saved|ideas?|inspo|inspiration|"
        r"collection|board)\b"
        r"|\bwhat(?:'s| is)\s+on\b.*\b(?:ideas?|inspo|inspiration|collection|board)\b"
        r"|\bwhat\s+(?:have|did)\s+i\s+(?:saved?|kept|collected|bookmarked)\b"
        r"|\bwhat\s+are\s+my\b.*\b(?:ideas?|inspo|inspiration|collection|board)\b",
        text,
        re.IGNORECASE,
    ):
        return VisionBoardCommand("show", board_name=board_name)
    if re.search(
        r"\b(?:what|which)\s+(?:vision\s+)?boards?\b|\bwhat\s+have\s+i\s+started\b",
        text,
        re.IGNORECASE,
    ):
        return VisionBoardCommand("list")

    if re.search(
        r"\bdo\s+i\s+have\b.*\b(?:ideas?|inspo|inspiration|collection|board)\b.*\bsaved?\b",
        text,
        re.IGNORECASE,
    ):
        return VisionBoardCommand("show", board_name=board_name)

    if source_url and (has_save or has_marker or has_future or board_name):
        return VisionBoardCommand(
            "add",
            board_name=board_name,
            item_text=_natural_item_text(text, board_name),
            source_url=source_url,
        )
    if has_save and (has_marker or board_name) and not source_url:
        item_text = _natural_item_text(text, board_name)
        if item_text is None and not re.search(r"\b(?:this|that|it)\b", text, re.I):
            return VisionBoardCommand("create", board_name=board_name)
        return VisionBoardCommand(
            "add",
            board_name=board_name,
            item_text=item_text,
        )
    if has_marker and (
        _INSPIRATION_RE.search(text)
        or re.search(
            r"\b(?:vision\s+board|collection|inspo|inspiration|bucket\s+list)\b",
            text,
            re.I,
        )
    ):
        if board_name:
            return VisionBoardCommand("create", board_name=board_name)
        if has_save:
            return VisionBoardCommand("create")

    # Ask before choosing a dated trip or an undated board for an otherwise vague ask.
    if (
        _AMBIGUOUS_PLAN_RE.search(text)
        and not _DATE_RE.search(text)
        and not _BOOKED_RE.search(text)
    ):
        return VisionBoardCommand("clarify", board_name=board_name, item_text=text)
    return None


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
    list_all = re.fullmatch(
        r"(?:show|open|list)(?:\s+my)?\s+vision\s+boards?[.!]?",
        clean,
        re.IGNORECASE,
    )
    if list_all:
        return VisionBoardCommand("list")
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
        r"(?:add|save)\s+(.+?)\s+to\s+(?:my\s+)?(.+?)\s+vision\s+board[.!]?",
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
    add_url_tail = re.fullmatch(
        r"(?:add|save)\s+(.+?)\s+to\s+(?:my\s+)?(.+?)\s+vision\s+board[.!]?\s+(https://\S+)",
        clean,
        re.IGNORECASE,
    )
    if add_url_tail:
        try:
            source_url = normalize_source_url(_command_url(add_url_tail.group(3)))
        except ValueError:
            source_url = _command_url(add_url_tail.group(3))
        return VisionBoardCommand(
            "add",
            board_name=_command_board_name(add_url_tail.group(2)),
            item_text=add_url_tail.group(1).strip(),
            source_url=source_url,
        )
    add_url_after = re.fullmatch(
        r"(?:add|save)\s+(.+?)\s+to\s+(?:my\s+)?(.+?)\s+vision\s+board\s*:\s*(https://\S+)[.!]?",
        clean,
        re.IGNORECASE,
    )
    if add_url_after:
        try:
            source_url = normalize_source_url(_command_url(add_url_after.group(3)))
        except ValueError:
            source_url = _command_url(add_url_after.group(3))
        return VisionBoardCommand(
            "add",
            board_name=_command_board_name(add_url_after.group(2)),
            item_text=add_url_after.group(1).strip(),
            source_url=source_url,
        )
    embedded_url = _command_url(clean)
    if embedded_url:
        try:
            normalized = normalize_source_url(embedded_url)
        except ValueError:
            normalized = embedded_url
        if source_type_for_url(normalized) == "instagram_reel":
            item_text = _URL_RE.sub("", clean, count=1).strip(" :,-")
            return VisionBoardCommand(
                "add",
                item_text=item_text or None,
                source_url=normalized,
            )
    return _natural_command(clean)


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


async def get_board(repo: Any, tenant_id: UUID, user_id: UUID, board_id: UUID) -> dict[str, object]:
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


def _board_summary(view: Mapping[str, object]) -> str:
    board = view.get("board")
    items = view.get("items")
    if not isinstance(board, Mapping) or not isinstance(items, list):
        return "Your vision board is saved."
    lines = [
        f"{board.get('name', 'Vision board')} · {len(items)} saved idea"
        + ("s" if len(items) != 1 else "")
    ]
    for item in items[:8]:
        if isinstance(item, Mapping):
            title = str(item.get("title") or "Saved inspiration")
            location = str(item.get("location") or "")
            lines.append(f"• {title}" + (f" · {location}" if location else ""))
    if len(items) > 8:
        lines.append(f"…and {len(items) - 8} more")
    return "\n".join(lines)


async def _whatsapp_card_attachment(
    coordinator: Any, repo: Any, envelope: Any, board: Any
) -> tuple:
    """Create one private provider media attachment when WhatsApp is available."""

    if getattr(envelope, "channel", None) is not Channel.WHATSAPP:
        return ()
    providers = getattr(coordinator, "provider_registry", None)
    if providers is None:
        return ()
    try:
        from .vision_board_cards import build_private_vision_board_card

        # ponytail: keep the small provider upload inline; move to a post-commit worker if
        # card volume grows enough for orphaned media to matter.
        card = await build_private_vision_board_card(
            repo, providers.storage, envelope.tenant_id, envelope.user_id, board.id
        )
    except Exception:
        logger.warning("vision board card build failed", exc_info=True)
        return ()
    return await _whatsapp_image_attachment(
        coordinator,
        envelope,
        card.content,
        filename=card.attachment.filename,
        content_type=card.attachment.content_type,
    )


async def _whatsapp_image_attachment(
    coordinator: Any,
    envelope: Any,
    content: bytes,
    *,
    filename: str,
    content_type: str,
) -> tuple[MessageAttachment, ...]:
    """Upload an explicitly selected private image for one WhatsApp reply."""

    if getattr(envelope, "channel", None) is not Channel.WHATSAPP:
        return ()
    registry = getattr(coordinator, "channel_registry", None)
    adapter = registry.get("whatsapp") if registry is not None else None
    upload = getattr(adapter, "upload_media", None)
    if not callable(upload) or not content_type.casefold().startswith("image/"):
        return ()
    try:
        media_id = await upload(content, filename=filename, content_type=content_type)
    except Exception:
        logger.warning("WhatsApp image upload failed", exc_info=True)
        return ()
    if not isinstance(media_id, str) or not media_id.strip():
        return ()
    return (
        MessageAttachment(
            filename=filename,
            content_type=content_type,
            external_id=media_id,
            size_bytes=len(content),
        ),
    )


def _clarification_choice(text: str) -> str | None:
    """Resolve the one follow-up needed for an ambiguous planning request."""

    if re.search(
        r"\b(?:nothing|nothing\s+is|no)\s+(?:booked|reserved|confirmed|planned)\b",
        text,
        re.IGNORECASE,
    ) or _INSPIRATION_RE.search(text):
        return "future"
    if _BOOKED_RE.search(text) or _DATE_RE.search(text):
        return "booked"
    return None


async def handle_command(
    coordinator: Any, repo: Any, envelope: Any, conversation: Any
) -> str | None:
    """Apply one explicit board command inside the caller's owner-scoped transaction."""

    from .outbox import queue_reply

    metadata = dict(conversation.metadata_json or {})
    command = parse_command(envelope.text)
    pending = metadata.get("vision_board_clarification")
    if command is None and isinstance(pending, Mapping):
        choice = _clarification_choice(envelope.text)
        if choice == "future":
            board_name = _command_board_name(str(pending.get("board_name") or ""))
            board_name = board_name or _natural_board_name(envelope.text)
            if not board_name:
                conversation.metadata_json = {
                    **metadata,
                    "vision_board_clarification": {
                        **dict(pending),
                        "awaiting": "destination",
                    },
                }
                return await queue_reply(
                    coordinator,
                    repo,
                    envelope,
                    "Great — I’ll keep this undated for future inspiration. Which city or region "
                    "should I save it under?",
                )
            normalized = normalize_board_name(board_name)
            board = await repo.get_vision_board_by_name(
                envelope.tenant_id, envelope.user_id, normalized
            )
            if board is None:
                await repo.create_vision_board(
                    envelope.tenant_id,
                    owner_user_id=envelope.user_id,
                    name=" ".join(board_name.split()),
                    normalized_name=normalized,
                    destination=" ".join(board_name.split()),
                )
                board = await repo.get_vision_board_by_name(
                    envelope.tenant_id, envelope.user_id, normalized
                )
            if board is not None:
                conversation.metadata_json = {
                    **metadata,
                    "vision_board_clarification": None,
                    "active_vision_board_id": str(board.id),
                }
                return await queue_reply(
                    coordinator,
                    repo,
                    envelope,
                    f"Perfect — I’ll keep {board.name} as an undated inspiration board. "
                    "Send me a link, photo, or describe an idea whenever you find one.",
                )
        elif choice == "booked":
            conversation.metadata_json = {**metadata, "vision_board_clarification": None}
            return await queue_reply(
                coordinator,
                repo,
                envelope,
                "Got it — I’ll treat this as a real trip. Tell me the destination and any "
                "dates or bookings you already have, and I’ll build from there.",
            )
    if command is None:
        return None

    board = None
    if command.board_name:
        board = await repo.get_vision_board_by_name(
            envelope.tenant_id,
            envelope.user_id,
            normalize_board_name(command.board_name),
        )
    elif metadata.get("active_vision_board_id"):
        try:
            board = await _owned_board(
                repo,
                envelope.tenant_id,
                envelope.user_id,
                UUID(str(metadata["active_vision_board_id"])),
            )
        except (ValueError, TenantScopeError):
            board = None

    if command.action == "clarify":
        conversation.metadata_json = {
            **metadata,
            "vision_board_clarification": {
                "board_name": command.board_name,
                "source_message_id": str(envelope.envelope_id),
            },
        }
        destination = f" for {command.board_name}" if command.board_name else ""
        return await queue_reply(
            coordinator,
            repo,
            envelope,
            "Before I set this up"
            + destination
            + ", do you have anything booked yet, or is this just to keep for future "
            "plans/inspo? I can make a dated trip from bookings or keep an undated "
            "inspiration board.",
        )

    if command.action == "create":
        if not command.board_name:
            return await queue_reply(
                coordinator, repo, envelope, "Tell me the board name, like “Paris”."
            )
        if board is None:
            normalized = normalize_board_name(command.board_name)
            await repo.create_vision_board(
                envelope.tenant_id,
                owner_user_id=envelope.user_id,
                name=" ".join(command.board_name.split()),
                normalized_name=normalized,
                destination=" ".join(command.board_name.split()),
            )
            board = await repo.get_vision_board_by_name(
                envelope.tenant_id, envelope.user_id, normalized
            )
        assert board is not None
        conversation.metadata_json = {**metadata, "active_vision_board_id": str(board.id)}
        attachments = await _whatsapp_card_attachment(coordinator, repo, envelope, board)
        return await queue_reply(
            coordinator,
            repo,
            envelope,
            f"Your {board.name} vision board is ready. Send a link or say "
            f"“add an idea to my {board.name} vision board.”",
            attachments=attachments,
        )

    if command.action == "show":
        if board is None:
            return await queue_reply(
                coordinator,
                repo,
                envelope,
                f"I don't have a {command.board_name or 'matching'} vision board yet. "
                f"Say “create a {command.board_name or 'Paris'} vision board.”",
            )
        conversation.metadata_json = {**metadata, "active_vision_board_id": str(board.id)}
        view = await get_board(repo, envelope.tenant_id, envelope.user_id, board.id)
        attachments = await _whatsapp_card_attachment(coordinator, repo, envelope, board)
        return await queue_reply(
            coordinator,
            repo,
            envelope,
            _board_summary(view),
            attachments=attachments,
        )

    if command.action == "list":
        boards = await list_boards(repo, envelope.tenant_id, envelope.user_id)
        if not boards:
            return await queue_reply(
                coordinator,
                repo,
                envelope,
                "You don't have a vision board yet. Say “create a Paris vision board.”",
            )
        lines = ["Your vision boards:"]
        lines.extend(
            f"• {board['name']} · {board['item_count']} saved idea"
            + ("s" if board["item_count"] != 1 else "")
            for board in boards[:20]
        )
        return await queue_reply(coordinator, repo, envelope, "\n".join(lines))

    if command.action != "add":
        return None
    if board is None and command.board_name:
        normalized = normalize_board_name(command.board_name)
        await repo.create_vision_board(
            envelope.tenant_id,
            owner_user_id=envelope.user_id,
            name=" ".join(command.board_name.split()),
            normalized_name=normalized,
            destination=" ".join(command.board_name.split()),
        )
        board = await repo.get_vision_board_by_name(
            envelope.tenant_id, envelope.user_id, normalized
        )
    if board is None:
        return await queue_reply(
            coordinator,
            repo,
            envelope,
            "Tell me which vision board to use, like “add this to my Paris vision board.”",
        )

    title = command.item_text
    if title:
        title = re.sub(r"https://[^\s<>]+", "", title, flags=re.IGNORECASE)
        title = " ".join(title.split()).strip(" :,-")
    if not title or title.casefold() in {"this", "that", "it", "this reel", "this link"}:
        title = "Saved Instagram Reel" if command.source_url else "Saved inspiration"
    if not title and not command.source_url:
        return await queue_reply(
            coordinator,
            repo,
            envelope,
            "Send a link or describe the idea you want saved to this board.",
        )

    view = await add_item(
        repo,
        envelope.tenant_id,
        envelope.user_id,
        board.id,
        title=title,
        source_url=command.source_url,
    )
    conversation.metadata_json = {**metadata, "active_vision_board_id": str(board.id)}
    response = (
        f"Already saved that to {board.name}."
        if view.get("duplicate")
        else f"Saved to {board.name}: {title or 'your inspiration'}."
    )
    if command.source_url:
        response += f"\n{command.source_url}"
    attachments = await _whatsapp_card_attachment(coordinator, repo, envelope, board)
    return await queue_reply(
        coordinator,
        repo,
        envelope,
        response,
        attachments=attachments,
    )


__all__ = [
    "VisionBoardCommand",
    "add_item",
    "create_board",
    "get_board",
    "handle_command",
    "list_boards",
    "normalize_board_name",
    "normalize_source_url",
    "parse_command",
    "remove_item",
    "source_type_for_url",
    "update_board",
]
