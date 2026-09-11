"""Semantic routing is bounded, owner-scoped, and never model-authored execution."""

import json
from uuid import UUID

import pytest
from sqlalchemy import select
from tests.integration.test_channel_linking import envelope, setup
from tests.integration.test_inbox import runtime_for
from tests.integration.test_postgres_persistence import engine, pytestmark  # noqa: F401

from vayca_agent.db.models import OutboundDelivery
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
        payload = request.messages[1][1]
        assert "PRIVATE PEER DETAILS" not in payload
        assert "We have a week in Paris" in payload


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
    reply = await send(choices[0]["title"], choices[0]["id"])
    assert "Where are you going" in reply["text"]
    assert not provider.calls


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
    payload = provider.calls[0].messages[1][1]
    assert "We have a week in Mumbai" in payload
    assert "We also saved a Paris trip" in payload
