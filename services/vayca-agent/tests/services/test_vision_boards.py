from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import uuid4

import pytest

from vayca_agent.services.vision_boards import (
    add_item,
    normalize_board_name,
    normalize_source_url,
    parse_command,
    source_type_for_url,
)


def test_saved_links_are_https_and_reel_links_are_classified() -> None:
    url = normalize_source_url("https://www.instagram.com/reel/ABC/?utm_source=share#clip")
    assert url == "https://www.instagram.com/reel/ABC/?utm_source=share"
    assert source_type_for_url(url) == "instagram_reel"
    assert normalize_board_name("  Paris   Ideas ") == "paris ideas"
    with pytest.raises(ValueError, match="HTTPS"):
        normalize_source_url("http://example.com/idea")
    with pytest.raises(ValueError, match="HTTPS"):
        normalize_source_url("https://user:pass@example.com/idea")


def test_local_command_parser_handles_named_boards_and_bare_reels() -> None:
    create = parse_command("Create a Paris vision board")
    assert create is not None and (create.action, create.board_name) == ("create", "Paris")
    add = parse_command(
        "Add https://www.instagram.com/reel/ABC/ to my Paris vision board"
    )
    assert add is not None and add.action == "add"
    assert add.board_name == "Paris"
    assert add.source_url == "https://www.instagram.com/reel/ABC"
    show = parse_command("what's on my Paris vision board?")
    assert show is not None and (show.action, show.board_name) == ("show", "Paris")
    bare = parse_command("https://www.instagram.com/reel/ABC/")
    assert bare is not None and bare.board_name is None and bare.source_url.endswith("/ABC")
    assert parse_command("https://example.com/not-a-reel") is None


@pytest.mark.asyncio
async def test_add_item_is_idempotent_and_returns_share_card_metadata() -> None:
    tenant_id, user_id, board_id = uuid4(), uuid4(), uuid4()
    now = datetime.now(UTC)
    board = SimpleNamespace(
        id=board_id,
        owner_user_id=user_id,
        name="Paris",
        destination="Paris",
        description="",
        status="active",
        created_at=now,
        updated_at=now,
    )
    item = SimpleNamespace(
        id=uuid4(),
        title="A quiet wine bar",
        source_url="https://www.instagram.com/reel/ABC",
        source_type="instagram_reel",
        location=None,
        note="",
        preview_image_url="https://cdn.example.com/paris.jpg",
        canonical_place_id=None,
        position=0,
        created_at=now,
        updated_at=now,
    )

    class Session:
        async def flush(self):
            return None

    class Repo:
        session = Session()

        async def get_vision_board(self, tenant, board):
            assert (tenant, board) == (tenant_id, board_id)
            return globals_board

        async def list_vision_board_items(self, tenant, board):
            assert (tenant, board) == (tenant_id, board_id)
            return [globals_item]

        async def create_vision_board_item(self, tenant, **kwargs):
            assert tenant == tenant_id
            assert kwargs["source_type"] == "instagram_reel"
            return globals_item, False

    globals_board, globals_item = board, item
    result = await add_item(
        Repo(),
        tenant_id,
        user_id,
        board_id,
        source_url="https://www.instagram.com/reel/ABC#clip",
        preview_image_url="https://cdn.example.com/paris.jpg",
        title="A quiet wine bar",
    )
    assert result["duplicate"] is True
    assert result["added_item_id"] == str(item.id)
    assert result["share_card"] == {
        "title": "Paris",
        "subtitle": "Paris · 1 saved idea",
        "preview_image_url": "https://cdn.example.com/paris.jpg",
    }
