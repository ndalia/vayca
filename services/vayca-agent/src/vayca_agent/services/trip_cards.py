"""Deterministic private trip cards for channel delivery."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date
from io import BytesIO
from typing import Any

from PIL import Image, ImageDraw, ImageFont, ImageOps

CARD_CONTENT_TYPE = "image/png"
CARD_FILENAME = "vayca-trip-card.png"
CARD_WIDTH = 1080
CARD_HEIGHT = 1350
_PAPER = "#F7F1E8"
_CARD = "#FFFDF9"
_NAVY = "#17233C"
_COBALT = "#2E5BFF"
_MUTED = "#716E68"


def _text(value: object, fallback: str = "", limit: int = 120) -> str:
    cleaned = " ".join(str(value or "").split())
    return (cleaned or fallback)[:limit]


def _font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    return ImageFont.load_default(size=size)


def _wrap(draw: ImageDraw.ImageDraw, value: str, font: Any, width: int, limit: int) -> list[str]:
    lines: list[str] = []
    current = ""
    for word in value.split():
        candidate = f"{current} {word}".strip()
        if current and draw.textlength(candidate, font=font) > width:
            lines.append(current)
            current = word
        else:
            current = candidate
    if current:
        lines.append(current)
    return lines[:limit] or [""]


def _date_label(start: object, end: object) -> str:
    try:
        first = date.fromisoformat(str(start)[:10])
        last = date.fromisoformat(str(end)[:10])
    except (TypeError, ValueError):
        return "Dates to be confirmed"
    if first == last:
        return f"{first.strftime('%b')} {first.day}, {first.year}"
    if first.year == last.year:
        return f"{first.strftime('%b')} {first.day} – {last.strftime('%b')} {last.day}, {last.year}"
    return (
        f"{first.strftime('%b')} {first.day}, {first.year} – "
        f"{last.strftime('%b')} {last.day}, {last.year}"
    )


def _hero(content: bytes) -> Image.Image:
    with Image.open(BytesIO(content)) as original:
        image = ImageOps.exif_transpose(original).convert("RGB")
    scale = max(CARD_WIDTH / image.width, 620 / image.height)
    image = image.resize((round(image.width * scale), round(image.height * scale)))
    left = max((image.width - CARD_WIDTH) // 2, 0)
    top = max((image.height - 620) // 2, 0)
    return image.crop((left, top, left + CARD_WIDTH, top + 620))


def _facts(view: Mapping[str, object]) -> tuple[str, str, list[str], list[str]]:
    trip = view.get("trip")
    trip = trip if isinstance(trip, Mapping) else {}
    destination = _text(trip.get("destination") or trip.get("name"), "Your trip", 80)
    dates = _date_label(trip.get("starts_on"), trip.get("ends_on"))
    travelers = []
    for traveler in view.get("travelers") if isinstance(view.get("travelers"), list) else []:
        if isinstance(traveler, Mapping):
            name = _text(traveler.get("display_name"), limit=40)
            if name and name not in travelers:
                travelers.append(name)
    highlights = []
    for item in view.get("items") if isinstance(view.get("items"), list) else []:
        if not isinstance(item, Mapping) or item.get("kind") == "flight":
            continue
        if item.get("status") == "cancelled":
            continue
        title = _text(item.get("title"), limit=52)
        if title and title not in highlights:
            highlights.append(title)
        if len(highlights) == 3:
            break
    return destination, dates, travelers[:4], highlights


def render_trip_card(view: Mapping[str, object], hero_content: bytes) -> bytes:
    """Render canonical trip facts over one owned source image."""

    destination, dates, travelers, highlights = _facts(view)
    image = Image.new("RGB", (CARD_WIDTH, CARD_HEIGHT), _PAPER)
    image.paste(_hero(hero_content), (0, 0))
    overlay = Image.new("RGBA", (CARD_WIDTH, CARD_HEIGHT), (23, 35, 60, 0))
    ImageDraw.Draw(overlay).rectangle((0, 0, CARD_WIDTH, 620), fill=(23, 35, 60, 155))
    image = Image.alpha_composite(image.convert("RGBA"), overlay).convert("RGB")
    draw = ImageDraw.Draw(image)
    draw.text((76, 70), "VAYCA  /  YOUR TRIP", fill="#FFFFFF", font=_font(28))
    title_font = _font(76)
    title_y = 170
    for line in _wrap(draw, destination, title_font, 850, 2):
        draw.text((76, title_y), line, fill="#FFFFFF", font=title_font)
        title_y += 86
    draw.text((76, 430), dates, fill="#FFFFFF", font=_font(30))
    if travelers:
        names = " + ".join(travelers[:3])
        if len(travelers) > 3:
            names += f" + {len(travelers) - 3}"
        draw.text((76, 478), "With " + names, fill="#FFFFFF", font=_font(27))

    draw.rounded_rectangle((52, 558, CARD_WIDTH - 52, CARD_HEIGHT - 52), radius=36, fill=_CARD)
    draw.text((96, 646), "A FEW PLACES TO LOOK FORWARD TO", fill=_COBALT, font=_font(24))
    y = 720
    for highlight in highlights:
        draw.ellipse((98, y + 5, 122, y + 29), fill=_COBALT)
        draw.text((150, y), highlight, fill=_NAVY, font=_font(34))
        y += 76
    if not highlights:
        draw.text((96, y), "Your itinerary is ready to shape.", fill=_NAVY, font=_font(34))
    draw.rounded_rectangle((96, 1154, CARD_WIDTH - 96, 1240), radius=22, fill=_COBALT)
    draw.text(
        (CARD_WIDTH // 2, 1197),
        "OPEN TRIP",
        fill="#FFFFFF",
        font=_font(28),
        anchor="mm",
    )
    output = BytesIO()
    image.save(output, format="PNG", optimize=True)
    return output.getvalue()


__all__ = ["CARD_CONTENT_TYPE", "CARD_FILENAME", "render_trip_card"]
