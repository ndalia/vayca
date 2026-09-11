from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import uuid4

import pytest

from vayca_agent.services.vision_boards import (
    add_item,
    handle_command,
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
    add = parse_command("Add https://www.instagram.com/reel/ABC/ to my Paris vision board")
    assert add is not None and add.action == "add"
    assert add.board_name == "Paris"
    assert add.source_url == "https://www.instagram.com/reel/ABC"
    show = parse_command("what's on my Paris vision board?")
    assert show is not None and (show.action, show.board_name) == ("show", "Paris")
    bare = parse_command("https://www.instagram.com/reel/ABC/")
    assert bare is not None and bare.board_name is None and bare.source_url.endswith("/ABC")
    assert parse_command("https://example.com/not-a-reel") is None
    listed = parse_command("show my vision boards")
    assert listed is not None and listed.action == "list"
    saved = parse_command("Save this to my Paris vision board: https://www.instagram.com/reel/XYZ/")
    assert saved is not None and saved.source_url.endswith("/XYZ")
    saved_tail = parse_command(
        "Save this to my Paris vision board https://www.instagram.com/reel/TAIL/"
    )
    assert saved_tail is not None and saved_tail.board_name == "Paris"
    shared = parse_command("This market looks great https://www.instagram.com/reel/XYZ/")
    assert shared is not None and shared.item_text == "This market looks great"


def test_conversational_board_inference_does_not_need_exact_commands() -> None:
    create = parse_command("I'd like to keep some Paris ideas for later")
    assert create is not None
    assert (create.action, create.board_name, create.item_text) == ("create", "Paris", None)

    add = parse_command("I found a quiet market in Paris and want to save it for later")
    assert add is not None
    assert (add.action, add.board_name, add.item_text) == (
        "add",
        "Paris",
        "I found a quiet market",
    )

    show = parse_command("What have I saved for Paris?")
    assert show is not None and (show.action, show.board_name) == ("show", "Paris")

    clarification = parse_command("Can we plan something for Paris?")
    assert clarification is not None
    assert (clarification.action, clarification.board_name) == ("clarify", "Paris")
    assert parse_command("I want to plan a trip to Paris") is None

    save = parse_command("Can you save a few cafes in Lisbon for later?")
    assert save is not None
    assert (save.action, save.board_name, save.item_text) == ("add", "Lisbon", "a few cafes")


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


@pytest.mark.asyncio
async def test_whatsapp_command_saves_reel_without_model_or_fetch(monkeypatch) -> None:
    tenant_id, user_id, board_id = uuid4(), uuid4(), uuid4()
    board = SimpleNamespace(id=board_id, owner_user_id=user_id, name="Paris")
    envelope = SimpleNamespace(
        tenant_id=tenant_id,
        user_id=user_id,
        text="Add https://www.instagram.com/reel/ABC/ to my Paris vision board",
    )
    conversation = SimpleNamespace(metadata_json={})
    saved: dict[str, object] = {}

    class Repo:
        async def get_vision_board_by_name(self, tenant, owner, name):
            assert (tenant, owner, name) == (tenant_id, user_id, "paris")
            return board

    async def fake_add_item(repo, tenant, owner, selected_board, **kwargs):
        saved.update(kwargs)
        assert (tenant, owner, selected_board) == (tenant_id, user_id, board_id)
        return {"duplicate": False}

    async def fake_queue_reply(coordinator, repo, message, reply, **kwargs):
        return reply

    monkeypatch.setattr("vayca_agent.services.vision_boards.add_item", fake_add_item)
    monkeypatch.setattr("vayca_agent.services.outbox.queue_reply", fake_queue_reply)
    reply = await handle_command(object(), Repo(), envelope, conversation)

    assert "Saved to Paris" in reply
    assert saved == {
        "title": "Saved Instagram Reel",
        "source_url": "https://www.instagram.com/reel/ABC",
    }
    assert conversation.metadata_json["active_vision_board_id"] == str(board_id)


@pytest.mark.asyncio
async def test_ambiguous_planning_asks_booked_or_future_then_sets_active_board(monkeypatch) -> None:
    tenant_id, user_id, board_id = uuid4(), uuid4(), uuid4()
    board = SimpleNamespace(id=board_id, owner_user_id=user_id, name="Paris")
    conversation = SimpleNamespace(metadata_json={})
    replies: list[str] = []

    class Repo:
        async def get_vision_board_by_name(self, tenant, owner, name):
            assert (tenant, owner, name) == (tenant_id, user_id, "paris")
            return board

    async def fake_queue_reply(coordinator, repo, message, reply, **kwargs):
        replies.append(reply)
        return reply

    monkeypatch.setattr("vayca_agent.services.outbox.queue_reply", fake_queue_reply)
    ask = SimpleNamespace(
        tenant_id=tenant_id,
        user_id=user_id,
        envelope_id=uuid4(),
        text="Can we plan something for Paris?",
    )
    first = await handle_command(object(), Repo(), ask, conversation)
    assert "booked yet" in first
    assert conversation.metadata_json["vision_board_clarification"]["board_name"] == "Paris"

    answer = SimpleNamespace(
        tenant_id=tenant_id,
        user_id=user_id,
        text="No, this is just future inspiration",
    )
    second = await handle_command(object(), Repo(), answer, conversation)
    assert "undated inspiration board" in second
    assert conversation.metadata_json["active_vision_board_id"] == str(board_id)
    assert conversation.metadata_json["vision_board_clarification"] is None
