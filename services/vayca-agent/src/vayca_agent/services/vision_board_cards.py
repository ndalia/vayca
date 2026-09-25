"""Private, deterministic vision-board cards for channel delivery."""

from __future__ import annotations

import warnings
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from hashlib import sha256
from io import BytesIO
from typing import Any
from uuid import UUID

from PIL import Image, ImageDraw, ImageFont, ImageOps

from vayca_agent.db.models import VisionBoard, VisionBoardItem
from vayca_agent.db.repositories import TenantScopeError
from vayca_agent.domain.messages import MessageAttachment
from vayca_agent.providers.base import StorageProvider

CARD_CONTENT_TYPE = "image/png"
CARD_FILENAME = "vayca-vision-board.png"
CARD_WIDTH = 1080
CARD_HEIGHT = 1350
MAX_RENDERED_ITEMS = 8
MAX_TRIP_CARD_PIXELS = 20_000_000
TRIP_CARD_FILENAME = "vayca-trip-card.png"

_PAPER = "#F7F1E8"
_CARD = "#FFFDF9"
_NAVY = "#17233C"
_COBALT = "#2E5BFF"
_SAND = "#D9C2A5"
_MUTED = "#716E68"


@dataclass(frozen=True, slots=True)
class StoredVisionBoardCard:
    """An owner-scoped card and its private storage reference."""

    attachment: MessageAttachment
    storage_key: str
    content_sha256: str
    content: bytes = field(repr=False)


def _value(record: Any, key: str, default: object = None) -> object:
    if isinstance(record, Mapping):
        return record.get(key, default)
    return getattr(record, key, default)


def _text(value: object, *, fallback: str = "", limit: int = 300) -> str:
    if value is None:
        return fallback
    result = " ".join(str(value).split())
    return result[:limit]


def _font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    return ImageFont.load_default(size=size)


def _truncate(draw: ImageDraw.ImageDraw, value: str, font: Any, max_width: int) -> str:
    if draw.textlength(value, font=font) <= max_width:
        return value
    suffix = "…"
    while value and draw.textlength(value + suffix, font=font) > max_width:
        value = value[:-1]
    return (value.rstrip() + suffix) if value else suffix


def _lines(
    draw: ImageDraw.ImageDraw,
    value: str,
    font: Any,
    max_width: int,
    max_lines: int,
) -> list[str]:
    words = value.split()
    if not words:
        return [""]
    result: list[str] = []
    current = ""
    for word in words:
        candidate = f"{current} {word}".strip()
        if current and draw.textlength(candidate, font=font) > max_width:
            result.append(current)
            current = word
        else:
            current = candidate
    if current:
        result.append(current)
    if len(result) <= max_lines:
        return result
    result = result[:max_lines]
    result[-1] = _truncate(draw, " ".join(result[-1:]) + " …", font, max_width)
    return result


def _source_label(value: object) -> str:
    source_type = str(value or "manual").casefold()
    return {"instagram_reel": "REEL", "link": "LINK"}.get(source_type, "NOTE")


def render_vision_board_card(
    board: VisionBoard | Mapping[str, object],
    items: Sequence[VisionBoardItem | Mapping[str, object]],
) -> bytes:
    """Render board facts only; no remote images or URLs are fetched."""

    image = Image.new("RGB", (CARD_WIDTH, CARD_HEIGHT), _PAPER)
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle(
        (56, 56, CARD_WIDTH - 56, CARD_HEIGHT - 56),
        radius=42,
        fill=_CARD,
        outline=_SAND,
        width=3,
    )
    draw.rectangle((56, 56, CARD_WIDTH - 56, 82), fill=_COBALT)

    margin = 112
    draw.text((margin, 126), "VAYCA  /  VISION BOARD", fill=_COBALT, font=_font(26))
    title_font = _font(68)
    title = _text(_value(board, "name"), fallback="Travel inspiration", limit=200)
    title_lines = _lines(draw, title, title_font, CARD_WIDTH - (margin * 2), 2)
    title_y = 194
    title_height = 78
    for line in title_lines:
        draw.text((margin, title_y), line, fill=_NAVY, font=title_font)
        title_y += title_height

    destination = _text(_value(board, "destination"), fallback="Ideas without dates", limit=300)
    count = len(items)
    subtitle = f"{destination}  ·  {count} saved idea" + ("s" if count != 1 else "")
    draw.text((margin, title_y + 2), subtitle, fill=_MUTED, font=_font(28))
    divider_y = title_y + 72
    draw.line((margin, divider_y, CARD_WIDTH - margin, divider_y), fill=_SAND, width=3)

    row_y = divider_y + 34
    row_height = 102
    body_font = _font(30)
    small_font = _font(22)
    for index, item in enumerate(items[:MAX_RENDERED_ITEMS], start=1):
        draw.rounded_rectangle(
            (margin, row_y, CARD_WIDTH - margin, row_y + 86),
            radius=20,
            fill=_PAPER,
        )
        draw.ellipse((margin + 18, row_y + 18, margin + 68, row_y + 68), fill=_COBALT)
        draw.text(
            (margin + 43, row_y + 43),
            str(index),
            fill=_CARD,
            font=_font(24),
            anchor="mm",
        )
        item_title = _text(_value(item, "title"), fallback="Saved inspiration", limit=300)
        item_title = _truncate(draw, item_title, body_font, 640)
        draw.text((margin + 92, row_y + 16), item_title, fill=_NAVY, font=body_font)
        location = _text(_value(item, "location"), limit=500)
        source = _source_label(_value(item, "source_type"))
        detail = "  ·  ".join(value for value in (location, source) if value)
        if detail:
            draw.text(
                (margin + 92, row_y + 57),
                _truncate(draw, detail, small_font, 720),
                fill=_MUTED,
                font=small_font,
            )
        row_y += row_height

    remaining = count - MAX_RENDERED_ITEMS
    if remaining > 0:
        draw.text(
            (margin + 4, row_y + 2),
            f"+ {remaining} more idea" + ("s" if remaining != 1 else ""),
            fill=_COBALT,
            font=_font(26),
        )
        row_y += 48

    draw.text(
        (margin, CARD_HEIGHT - 132),
        "A loose collection to shape when the time feels right.",
        fill=_MUTED,
        font=_font(24),
    )
    output = BytesIO()
    image.save(output, format="PNG", optimize=True)
    return output.getvalue()


def render_trip_photo_card(
    trip: Mapping[str, object], travelers: Sequence[str], highlights: Sequence[str], photo: bytes
) -> bytes:
    """Compose a WhatsApp trip card from the traveler's selected photo and trip facts."""

    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(BytesIO(photo)) as source:
                if source.width * source.height > MAX_TRIP_CARD_PIXELS:
                    raise ValueError("selected trip photo is too large to compose")
                oriented = ImageOps.exif_transpose(source).convert("RGB")
                hero = ImageOps.fit(oriented, (CARD_WIDTH, 760), method=Image.Resampling.LANCZOS)
    except (Image.DecompressionBombError, Image.DecompressionBombWarning) as exc:
        raise ValueError("selected trip photo is too large to compose") from exc
    image = Image.new("RGB", (CARD_WIDTH, CARD_HEIGHT), _PAPER)
    image.paste(hero, (0, 0))
    overlay = Image.new("RGBA", (CARD_WIDTH, 235), (0, 0, 0, 0))
    shade = ImageDraw.Draw(overlay)
    for y in range(235):
        shade.line((0, y, CARD_WIDTH, y), fill=(17, 35, 60, round(190 * (1 - y / 235))))
    image.paste(overlay, (0, 525), overlay)
    draw = ImageDraw.Draw(image)
    margin = 80
    draw.text((margin, 525), "VAYCA  /  YOUR TRIP", fill="#F6F3ED", font=_font(24))
    title = _text(trip.get("name"), fallback="Your trip", limit=200)
    destination = _text(trip.get("destination"), limit=200)
    if destination and destination.casefold() not in title.casefold():
        title += f" · {destination}"
    title_font = _font(64)
    title_lines = _lines(draw, title, title_font, CARD_WIDTH - margin * 2, 2)
    title_y = 568
    for line in title_lines:
        draw.text((margin, title_y), line, fill="#FFFDF9", font=title_font)
        title_y += 75

    draw.rounded_rectangle((48, 722, CARD_WIDTH - 48, CARD_HEIGHT - 48), radius=36, fill=_CARD)
    left, right = 96, CARD_WIDTH - 96
    dates = " - ".join(
        value
        for value in (_text(trip.get("starts_on"), limit=40), _text(trip.get("ends_on"), limit=40))
        if value
    )
    if dates:
        draw.text((left, 775), dates, fill=_MUTED, font=_font(30))
    shown_travelers = [_text(name, limit=40) for name in travelers[:4] if _text(name, limit=40)]
    if len(travelers) > 4:
        shown_travelers.append(f"+{len(travelers) - 4} more")
    if shown_travelers:
        draw.text(
            (left, 828),
            _truncate(
                draw,
                "Traveling with " + ", ".join(shown_travelers),
                _font(25),
                right - left,
            ),
            fill=_NAVY,
            font=_font(25),
        )
    draw.line((left, 885, right, 885), fill=_SAND, width=3)
    draw.text((left, 912), "A FEW HIGHLIGHTS", fill=_COBALT, font=_font(22))
    highlight_font = _font(27)
    row_y = 958
    for index, highlight in enumerate(highlights[:3], start=1):
        draw.ellipse((left, row_y + 2, left + 34, row_y + 36), fill=_COBALT)
        draw.text((left + 17, row_y + 19), str(index), fill=_CARD, font=_font(18), anchor="mm")
        draw.text(
            (left + 54, row_y + 1),
            _truncate(draw, _text(highlight, limit=300), highlight_font, right - left - 54),
            fill=_NAVY,
            font=highlight_font,
        )
        row_y += 55
    button_box = (left, 1150, left + 250, 1212)
    draw.rounded_rectangle(button_box, radius=20, fill=_COBALT)
    draw.text((left + 34, 1171), "OPEN TRIP", fill=_CARD, font=_font(24))
    draw.text(
        (left, 1255),
        "A good trip starts with a place you want to be.",
        fill=_MUTED,
        font=_font(21),
    )
    output = BytesIO()
    image.save(output, format="PNG", optimize=True)
    return output.getvalue()


async def build_private_vision_board_card(
    repo: Any,
    storage: StorageProvider,
    tenant_id: UUID,
    user_id: UUID,
    board_id: UUID,
) -> StoredVisionBoardCard:
    """Render and persist one owner's board card below the private storage root."""

    board = await repo.get_vision_board(tenant_id, board_id)
    if board is None or board.owner_user_id != user_id:
        raise TenantScopeError("vision board is not available")
    items = await repo.list_vision_board_items(tenant_id, board.id)
    content = render_vision_board_card(board, items)
    storage_key = f"{tenant_id}/users/{user_id}/vision-boards/{board.id}/card.png"
    await storage.put(storage_key, content, content_type=CARD_CONTENT_TYPE)
    return StoredVisionBoardCard(
        attachment=MessageAttachment(
            filename=CARD_FILENAME,
            content_type=CARD_CONTENT_TYPE,
            storage_key=storage_key,
            size_bytes=len(content),
        ),
        storage_key=storage_key,
        content_sha256=sha256(content).hexdigest(),
        content=content,
    )


__all__ = [
    "TRIP_CARD_FILENAME",
    "CARD_CONTENT_TYPE",
    "CARD_FILENAME",
    "StoredVisionBoardCard",
    "build_private_vision_board_card",
    "render_trip_photo_card",
    "render_vision_board_card",
]
