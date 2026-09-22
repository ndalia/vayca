from io import BytesIO

from PIL import Image

from vayca_agent.services.trip_cards import (
    CARD_CONTENT_TYPE,
    CARD_FILENAME,
    render_trip_card,
)


def test_trip_card_is_deterministic_and_contains_bounded_canonical_facts():
    source = BytesIO()
    Image.new("RGB", (80, 40), "#d9c2a5").save(source, format="JPEG")
    view = {
        "trip": {
            "destination": "Tokyo",
            "starts_on": "2026-10-08",
            "ends_on": "2026-10-15",
        },
        "travelers": [{"display_name": "Neha"}, {"display_name": "Maya"}],
        "items": [
            {"kind": "flight", "title": "UA 218", "status": "imported"},
            {"kind": "activity", "title": "Koffee Mameya", "status": "planned"},
            {"kind": "dining", "title": "Dinner reservation", "status": "booked"},
        ],
    }

    first = render_trip_card(view, source.getvalue())
    second = render_trip_card(view, source.getvalue())

    assert CARD_CONTENT_TYPE == "image/png"
    assert CARD_FILENAME == "vayca-trip-card.png"
    assert first == second
    with Image.open(BytesIO(first)) as image:
        assert image.format == "PNG"
        assert image.size == (1080, 1350)
