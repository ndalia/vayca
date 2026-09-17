"""Semantic routing is bounded, owner-scoped, and never model-authored execution."""

import json
from uuid import UUID

import pytest
from sqlalchemy import select
from tests.integration.test_channel_linking import envelope, setup
from tests.integration.test_inbox import runtime_for
from tests.integration.test_postgres_persistence import engine, pytestmark  # noqa: F401

from vayca_agent.db.models import Conversation, OutboundDelivery, Preference
from vayca_agent.services.conversation_intent import ConversationIntent, classify
from vayca_agent.services.inbox import process, receive
from vayca_agent.services.modeling import ModelResponse, ModelRouter, ModelTier


class IntentProvider:
    name = "fake"
    model = "fake-intent"

    def __init__(self, intent="full_plan", *, clear=True, fail=False, evidence=None):
        self.intent, self.clear, self.fail, self.evidence = intent, clear, fail, evidence
        self.calls = []

    async def generate_structured(self, request, *, tier):
        self.calls.append(request)
        if self.fail:
            raise TimeoutError("unavailable")
        text = json.loads(request.messages[1][1])["current_message"]
        return ModelResponse(
            provider=self.name,
            model=self.model,
            tier=tier,
            structured_output=ConversationIntent(
                intent=self.intent,
                clear=self.clear,
                evidence=self.evidence if self.evidence is not None else text[:300],
            ),
        )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "case", ["clear", "uncertain", "bad_evidence", "failure", "short", "wrong_owner"]
)
async def test_single_attempt_with_scoped_context_and_fail_closed_result(engine, case):  # noqa: F811
    factory, tenant, _, owner, peer = await setup(engine)
    runtime = runtime_for(factory, [])
    fast = IntentProvider(
        clear=case != "uncertain",
        fail=case == "failure",
        evidence="not in the message" if case == "bad_evidence" else None,
    )
    expensive = IntentProvider()
    runtime.coordinator.model_router = ModelRouter(
        {ModelTier.FAST: fast, ModelTier.BALANCED: expensive}
    )
    for person, text in [(owner, "We have a week in Paris"), (peer, "PRIVATE PEER DETAILS")]:
        source = envelope(tenant, text).model_copy(update={"user_id": person})
        await runtime.coordinator.persist_message(source, thread_id=source.external_thread_id)
    source = envelope(
        tenant, "yes" if case == "short" else "Could you sort out every day of that week for us?"
    ).model_copy(
        update={
            "user_id": owner,
            "external_thread_id": "not-owned"
            if case == "wrong_owner"
            else source.external_thread_id,
        }
    )
    result = await classify(runtime.coordinator, source)
    assert result == ("full_plan" if case == "clear" else None)
    assert len(fast.calls) == (0 if case in {"short", "wrong_owner"} else 1)
    assert not expensive.calls
    if fast.calls:
        request = fast.calls[0]
        assert request.latency_requirement_ms == 6000
        assert request.max_output_tokens == 200
        payload = json.loads(request.messages[1][1])
        assert payload["current_conversation_id"]
        assert len(payload["current_chat_messages"]) <= 4
        assert len(payload["other_recent_chat_messages"]) <= 4
        assert "PRIVATE PEER DETAILS" not in request.messages[1][1]
        assert "We have a week in Paris" in request.messages[1][1]


@pytest.mark.asyncio
async def test_unknown_reply_has_working_buttons_without_a_model_call(engine):  # noqa: F811
    factory, tenant, _, owner, _ = await setup(engine)
    runtime = runtime_for(factory, [])
    provider = IntentProvider()
    runtime.coordinator.model_router = ModelRouter({ModelTier.FAST: provider})

    async def send(text, clicked=None):
        source = envelope(tenant, text).model_copy(
            update={
                "user_id": owner,
                "metadata": {"interactive_reply_id": clicked} if clicked else {},
            }
        )
        job = await receive(
            runtime.coordinator,
            source,
            "whatsapp",
            source.external_message_id,
            {},
            source.external_thread_id,
        )
        assert await process(runtime, tenant, UUID(job["work_id"])) == "completed"
        async with factory() as session:
            row = await session.scalar(
                select(OutboundDelivery).order_by(OutboundDelivery.created_at.desc()).limit(1)
            )
            return row.message

    reply = await send("Unsure")
    assert "Tap an option" in reply["text"]
    choices = reply["metadata"]["whatsapp_choices"]
    assert len(choices) == 3 and all(len(item["title"]) <= 20 for item in choices)
    for text, prefix in (
        ("Hi there", "Hi!"),
        ("Thanks", "You're welcome!"),
        ("Yes", "I'm not sure what you're confirming."),
    ):
        reply = await send(text)
        assert reply["text"].startswith(prefix)
        assert len(reply["text"]) < 120
    assert not provider.calls
    reply = await send(choices[0]["title"], choices[0]["id"])
    assert "Where are you going" in reply["text"]
    assert not provider.calls


@pytest.mark.asyncio
async def test_new_whatsapp_greeting_onboards_preferences_and_next_actions(engine):  # noqa: F811
    factory, tenant, _, owner, _ = await setup(engine)
    runtime = runtime_for(factory, [])

    async def send(text, clicked=None):
        source = envelope(tenant, text).model_copy(
            update={
                "user_id": owner,
                "metadata": {"interactive_reply_id": clicked} if clicked else {},
            }
        )
        job = await receive(
            runtime.coordinator,
            source,
            "whatsapp",
            source.external_message_id,
            {},
            source.external_thread_id,
        )
        assert await process(runtime, tenant, UUID(job["work_id"])) == "completed"
        async with factory() as session:
            row = await session.scalar(
                select(OutboundDelivery).order_by(OutboundDelivery.created_at.desc()).limit(1)
            )
            return row.message

    first = await send("Hi")
    assert "recommendations" in first["text"]
    assert "What do you enjoy" in first["text"]
    assert {item["id"] for item in first["metadata"]["whatsapp_choices"]} == {
        "vayca:onboarding:interest:food",
        "vayca:onboarding:interest:culture",
        "vayca:onboarding:interest:outdoors",
    }

    pace = await send("Food, museums, and hiking")
    assert "What pace" in pace["text"]
    assert len(pace["metadata"]["whatsapp_choices"]) == 3

    complete = await send("", "vayca:onboarding:pace:relaxed")
    assert "You're all set" in complete["text"]
    assert "home airport" in complete["text"]
    assert {item["id"] for item in complete["metadata"]["whatsapp_choices"]} == {
        "vayca:intent:plan",
        "vayca:intent:recommend",
        "vayca:intent:view",
        "vayca:intent:save",
    }

    saved = await send("", "vayca:intent:save")
    assert "vision board" in saved["text"]
    assert "Saved to" not in saved["text"]
    typed_save = await send("Save future ideas")
    assert "Saved to" not in typed_save["text"]
    async with factory() as session:
        preferences = {
            row.preference_key: row.value["text"]
            for row in await session.scalars(select(Preference).where(Preference.user_id == owner))
        }
        conversation = await session.scalar(select(Conversation))
    assert preferences["travel_interests"] == "Food, museums, and hiking"
    assert preferences["travel_pace"] == "relaxed"
    assert conversation.metadata_json["onboarding_completed"] is True


@pytest.mark.asyncio
async def test_classifier_context_includes_recent_owner_chats(engine):  # noqa: F811
    factory, tenant, _, owner, _ = await setup(engine)
    runtime = runtime_for(factory, [])
    provider = IntentProvider()
    runtime.coordinator.model_router = ModelRouter({ModelTier.FAST: provider})
    first = envelope(tenant, "We have a week in Mumbai").model_copy(
        update={"user_id": owner, "external_thread_id": "mumbai-chat"}
    )
    second = envelope(tenant, "We also saved a Paris trip").model_copy(
        update={"user_id": owner, "external_thread_id": "paris-chat"}
    )
    await runtime.coordinator.persist_message(first, thread_id="mumbai-chat")
    await runtime.coordinator.persist_message(second, thread_id="paris-chat")
    current = envelope(tenant, "Could you sort out every day of that week for us?").model_copy(
        update={"user_id": owner, "external_thread_id": "mumbai-chat"}
    )
    assert await classify(runtime.coordinator, current) == "full_plan"
    prompt = provider.calls[0].messages[0][1]
    payload = json.loads(provider.calls[0].messages[1][1])
    assert payload["current_conversation_id"]
    assert "deictic references" in prompt
    assert "Never infer a trip or action from another chat" in prompt
    assert all(item["conversation_scope"] == "current" for item in payload["current_chat_messages"])
    assert all(
        item["conversation_scope"] == "other" for item in payload["other_recent_chat_messages"]
    )
    assert "We have a week in Mumbai" in provider.calls[0].messages[1][1]
    assert "We also saved a Paris trip" in provider.calls[0].messages[1][1]


@pytest.mark.asyncio
async def test_classifier_context_prioritizes_current_chat_when_other_chats_are_full(
    engine,  # noqa: F811
):  # noqa: F811
    factory, tenant, _, owner, _ = await setup(engine)
    runtime = runtime_for(factory, [])
    provider = IntentProvider()
    runtime.coordinator.model_router = ModelRouter({ModelTier.FAST: provider})

    for index in range(6):
        source = envelope(tenant, f"CURRENT CHAT CONTEXT {index}").model_copy(
            update={"user_id": owner, "external_thread_id": "current-chat"}
        )
        await runtime.coordinator.persist_message(source, thread_id="current-chat")
    for index in range(8):
        source = envelope(tenant, f"OTHER CHAT CONTEXT {index}").model_copy(
            update={"user_id": owner, "external_thread_id": f"other-chat-{index}"}
        )
        await runtime.coordinator.persist_message(source, thread_id=source.external_thread_id)

    current = envelope(tenant, "Could you plan the rest of this week?").model_copy(
        update={"user_id": owner, "external_thread_id": "current-chat"}
    )
    assert await classify(runtime.coordinator, current) == "full_plan"

    payload = json.loads(provider.calls[0].messages[1][1])
    assert len(payload["current_chat_messages"]) == 4
    assert len(payload["other_recent_chat_messages"]) == 4
    assert "recent_messages" not in payload  # Do not duplicate the eight bounded messages.
    assert all(
        item["conversation_id"] == payload["current_conversation_id"]
        for item in payload["current_chat_messages"]
    )
    assert all("CURRENT CHAT CONTEXT" in item["text"] for item in payload["current_chat_messages"])
    assert all(
        "OTHER CHAT CONTEXT" in item["text"] for item in payload["other_recent_chat_messages"]
    )
