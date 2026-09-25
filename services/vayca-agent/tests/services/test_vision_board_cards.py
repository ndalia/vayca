from datetime import UTC, datetime
from io import BytesIO
from types import SimpleNamespace
from uuid import uuid4

import pytest
from PIL import Image

from vayca_agent.db.repositories import TenantScopeError
from vayca_agent.domain.enums import Channel
from vayca_agent.providers.storage import LocalFilesystemStorage
from vayca_agent.services.vision_board_cards import (
    CARD_CONTENT_TYPE,
    TRIP_CARD_FILENAME,
    build_private_vision_board_card,
    render_trip_photo_card,
    render_vision_board_card,
)
from vayca_agent.services.vision_boards import _whatsapp_card_attachment


def _board(user_id, board_id):
    now = datetime.now(UTC)
    return SimpleNamespace(
        id=board_id,
        owner_user_id=user_id,
        name="Paris inspiration",
        destination="Paris",
        description="A loose list of places to revisit.",
        status="active",
        created_at=now,
        updated_at=now,
    )


def _item(title, source_type="instagram_reel", location=None):
    return SimpleNamespace(title=title, source_type=source_type, location=location)


def test_vision_board_card_is_deterministic_png_with_bounded_items():
    board = _board(uuid4(), uuid4())
    items = [_item("A quiet market", location="11th arrondissement") for _ in range(10)]
    first = render_vision_board_card(board, items)
    second = render_vision_board_card(board, items)

    assert first == second
    with Image.open(BytesIO(first)) as image:
        assert image.format == "PNG"
        assert image.size == (1080, 1350)


def test_trip_photo_card_uses_the_selected_photo_and_trip_details():
    selected_photo = BytesIO()
    Image.new("RGB", (32, 24), (220, 30, 40)).save(selected_photo, format="PNG")
    card = render_trip_photo_card(
        {
            "name": "Autumn trip",
            "destination": "Tokyo",
            "starts_on": "2026-10-01",
            "ends_on": "2026-10-05",
        },
        ["Neha", "Alex"],
        ["Meiji Shrine", "Sushi dinner", "TeamLab"],
        selected_photo.getvalue(),
    )

    with Image.open(BytesIO(card)) as image:
        assert image.format == "PNG"
        assert image.size == (1080, 1350)
        assert image.getpixel((20, 20)) == (220, 30, 40)
    assert TRIP_CARD_FILENAME == "vayca-trip-card.png"


def test_trip_photo_card_rejects_oversized_images_before_decoding(monkeypatch):
    class OversizedImage:
        width = 5_000
        height = 5_000

        def __enter__(self):
            return self

        def __exit__(self, *_):
            return None

    monkeypatch.setattr(
        "vayca_agent.services.vision_board_cards.Image.open", lambda _: OversizedImage()
    )
    with pytest.raises(ValueError, match="too large"):
        render_trip_photo_card({"name": "Trip"}, [], [], b"compressed image")


@pytest.mark.asyncio
async def test_private_card_is_stored_under_owner_scoped_key(tmp_path):
    tenant_id, user_id, board_id = uuid4(), uuid4(), uuid4()
    board = _board(user_id, board_id)

    class Repo:
        async def get_vision_board(self, tenant, selected):
            assert (tenant, selected) == (tenant_id, board_id)
            return board

        async def list_vision_board_items(self, tenant, selected):
            assert (tenant, selected) == (tenant_id, board_id)
            return [_item("A quiet market")]

    storage = LocalFilesystemStorage(tmp_path)
    result = await build_private_vision_board_card(Repo(), storage, tenant_id, user_id, board_id)

    assert result.attachment.content_type == CARD_CONTENT_TYPE
    assert result.attachment.storage_key == result.storage_key
    assert str(tenant_id) in result.storage_key
    assert str(user_id) in result.storage_key
    assert await storage.get(result.storage_key) == result.content


@pytest.mark.asyncio
async def test_private_card_rejects_a_board_owned_by_another_user(tmp_path):
    tenant_id, user_id, board_id = uuid4(), uuid4(), uuid4()

    class Repo:
        async def get_vision_board(self, tenant, selected):
            return _board(uuid4(), selected)

    with pytest.raises(TenantScopeError, match="vision board is not available"):
        await build_private_vision_board_card(
            Repo(), LocalFilesystemStorage(tmp_path), tenant_id, user_id, board_id
        )


@pytest.mark.asyncio
async def test_whatsapp_board_reply_uses_private_media_id(tmp_path):
    tenant_id, user_id, board_id = uuid4(), uuid4(), uuid4()
    board = _board(user_id, board_id)
    uploaded = []

    class Repo:
        session = SimpleNamespace()

        async def get_vision_board(self, tenant, selected):
            return board

        async def list_vision_board_items(self, tenant, selected):
            return [_item("A quiet market")]

    class Adapter:
        async def upload_media(self, content, *, filename, content_type):
            uploaded.append((content, filename, content_type))
            return "private-media-1"

    coordinator = SimpleNamespace(
        channel_registry=SimpleNamespace(get=lambda name: Adapter()),
        provider_registry=SimpleNamespace(storage=LocalFilesystemStorage(tmp_path)),
    )
    envelope = SimpleNamespace(
        channel=Channel.WHATSAPP,
        tenant_id=tenant_id,
        user_id=user_id,
    )
    attachments = await _whatsapp_card_attachment(coordinator, Repo(), envelope, board)

    assert len(attachments) == 1
    assert attachments[0].external_id == "private-media-1"
    assert attachments[0].storage_key is None
    assert uploaded and uploaded[0][1] == "vayca-vision-board.png"
