"""Real disposable Postgres; signed webhooks; no external sends or model calls."""

import asyncio
import hashlib
import hmac
import importlib
import json
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import httpx
import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import func, select
from tests.integration.test_postgres_persistence import engine, pytestmark  # noqa: F401

from vayca_agent.api.dependencies import AppContainer
from vayca_agent.channels.registry import ChannelRegistry
from vayca_agent.channels.whatsapp import WhatsAppChannelAdapter
from vayca_agent.config import Settings
from vayca_agent.db.models import (
    ChannelIdentity,
    ChannelLinkChallenge,
    Message,
    OutboundDelivery,
    WebhookEvent,
)
from vayca_agent.db.repositories import NotFoundError, Repository
from vayca_agent.db.session import create_session_factory
from vayca_agent.domain.enums import Channel
from vayca_agent.domain.messages import IncomingEnvelope, SendResult
from vayca_agent.main import create_app
from vayca_agent.services.channel_linking import (
    CONFLICT,
    INVALID,
    issue_challenge,
    phone_number,
    redact_link_codes,
    redeem_challenge,
)
from vayca_agent.services.coordinator import ApplicationCoordinator
from vayca_agent.services.runtime import Runtime


async def setup(database_engine):
    factory = create_session_factory(database_engine)
    async with factory() as session:
        repo = Repository(session)
        tenant = await repo.create_tenant("link", "Link")
        other = await repo.create_tenant("other", "Other")
        user = await repo.create_user(tenant.id, display_name="Owner")
        peer = await repo.create_user(tenant.id, display_name="Peer")
        await session.commit()
    return factory, tenant.id, other.id, user.id, peer.id


def envelope(tenant, command, phone="15550000001"):
    return IncomingEnvelope(
        tenant_id=tenant,
        user_id=uuid4(),  # Configured bootstrap authority must be ignored.
        channel=Channel.WHATSAPP,
        provider="whatsapp",
        external_message_id=str(uuid4()),
        external_thread_id=phone,
        sender=phone,
        text=command,
        timestamp=datetime.now(UTC),
    )


@pytest.mark.asyncio
async def test_link_security_replay_conflicts_and_registration_races(engine):  # noqa: F811
    factory, tenant, other, owner, peer = await setup(engine)
    coordinator = ApplicationCoordinator(factory)

    async def issue(phone="15550000001", user=owner):
        return await issue_challenge(coordinator, tenant, user, phone)

    async def redeem(code, phone="15550000001", scope=tenant):
        message = envelope(scope, code, phone)
        return await redeem_challenge(coordinator, message, message.external_message_id)

    with pytest.raises(NotFoundError):
        await issue(user=uuid4())
    for invalid in ("+１２３４５６７８", "1-555-000-0001", "0" * 11, "1" * 16):
        with pytest.raises(ValueError):
            phone_number(invalid)
    challenge = await issue("+15550000001")
    code = challenge["message"]
    for result in (
        await redeem(code, phone="15550000002"),
        await redeem(code, scope=other),
        await redeem(code[:-1] + ("A" if code[-1] != "A" else "B")),
        await redeem("vayca-link malformed"),
    ):
        assert result["response_text"] == INVALID
    results = await asyncio.gather(redeem(code), redeem(code))
    assert sum("is linked" in r["response_text"] for r in results) == 1
    assert sum(r["response_text"] == INVALID for r in results) == 1
    resolved = await coordinator.resolve_whatsapp_sender(envelope(tenant, "hello"))
    assert resolved.user_id == owner
    assert (await redeem(code))["response_text"] == INVALID
    expired = await issue("15550000002")
    async with factory() as session:
        row = await session.get(ChannelLinkChallenge, UUID(expired["challenge_id"]))
        row.expires_at = datetime.now(UTC) - timedelta(seconds=1)
        await session.commit()
    assert (await redeem(expired["message"], "15550000002"))["response_text"] == INVALID

    # Legacy + alias is not rewritten or transferred. Ownerless aliases also block linking.
    for index, existing_owner in enumerate((peer, None), 3):
        phone = f"1555000000{index}"
        async with factory() as session:
            await Repository(session).get_or_create_channel_identity(
                tenant,
                provider="whatsapp",
                channel=Channel.WHATSAPP,
                external_identity="+" + phone,
                user_id=existing_owner,
            )
            await session.commit()
        conflict = await issue(phone)
        assert (await redeem(conflict["message"], phone))["response_text"] == CONFLICT
        async with factory() as session:
            identity = await Repository(session).find_channel_identity(
                tenant,
                provider="whatsapp",
                channel=Channel.WHATSAPP,
                external_identity="+" + phone,
            )
            assert identity.user_id == existing_owner

    # Competing authenticated accounts cannot claim the same phone.
    a, b = await issue("15550000005"), await issue("15550000005", peer)
    results = await asyncio.gather(
        redeem(a["message"], "15550000005"), redeem(b["message"], "15550000005")
    )
    assert sum("is linked" in r["response_text"] for r in results) == 1
    assert sum(r["response_text"] == CONFLICT for r in results) == 1
    # Ordinary first-message bootstrap and linking share the same phone lock.
    race = await issue("15550000006")
    linked, registered = await asyncio.gather(
        redeem(race["message"], "15550000006"),
        coordinator.resolve_whatsapp_sender(envelope(tenant, "hello", "+15550000006")),
    )
    assert ("is linked" in linked["response_text"]) == (registered.user_id == owner)
    async with factory() as session:
        rows = list(await session.scalars(select(ChannelLinkChallenge)))
        assert all(code.split()[-1] not in row.token_hash for row in rows)
        receipts = list(await session.scalars(select(WebhookEvent)))
        assert all("vayca-link" not in json.dumps(row.payload) for row in receipts)
        assert await session.scalar(select(func.count()).select_from(Message)) == 0


@pytest.mark.asyncio
async def test_link_signed_http_and_private_auth(engine):  # noqa: F811
    factory, tenant, _, owner, peer = await setup(engine)
    adapter = WhatsAppChannelAdapter(
        access_token="test",
        phone_number_id="phone-1",
        app_secret="app-secret",
        verify_token="verify",
    )
    adapter.send = AsyncMock(
        return_value=SendResult(
            accepted=True,
            channel=Channel.WHATSAPP,
            external_message_id="linked-reply-1",
        )
    )
    registry = ChannelRegistry({"whatsapp": adapter})
    runtime = Runtime(ApplicationCoordinator(factory, channel_registry=registry), graph=None)
    settings = Settings(
        _env_file=None,
        app_env="test",
        internal_api_key="private",
        whatsapp_tenant_id=tenant,
        whatsapp_user_id=peer,
    )
    app = create_app(
        settings=settings,
        container=AppContainer(
            settings=settings,
            coordinator=runtime,
            channel_registry=registry,
        ),
    )
    headers = {"X-Tenant-ID": str(tenant), "X-User-ID": str(owner)}
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        path = "/v1/channel-links/whatsapp"
        body = {"expected_phone": "+15550000001", "user_id": str(peer)}
        assert (await client.post(path, headers=headers, json=body)).status_code == 401
        headers["X-Internal-API-Key"] = "private"
        response = await client.post(path, headers=headers, json=body)
        assert response.status_code == 200
        assert response.headers["cache-control"] == "no-store"
        challenge = response.json()
        code = challenge["message"]
        direct = await client.post(
            "/v1/messages",
            headers=headers,
            json={
                "text": code,
                "channel": "whatsapp",
                "provider": "whatsapp",
                "sender": "15550000001",
            },
        )
        assert direct.status_code == 422
        raw = json.dumps(
            {
                "entry": [
                    {
                        "changes": [
                            {
                                "field": "messages",
                                "value": {
                                    "metadata": {"phone_number_id": "phone-1"},
                                    "messages": [
                                        {
                                            "id": "link-1",
                                            "from": "15550000001",
                                            "timestamp": "1788444000",
                                            "type": "text",
                                            "text": {"body": code},
                                        }
                                    ],
                                },
                            }
                        ]
                    }
                ]
            }
        ).encode()
        assert (await client.post("/webhooks/whatsapp", content=raw)).status_code == 401
        signature = "sha256=" + hmac.new(b"app-secret", raw, hashlib.sha256).hexdigest()
        for _ in range(2):
            response = await client.post(
                "/webhooks/whatsapp", content=raw, headers={"X-Hub-Signature-256": signature}
            )
            assert response.status_code == 200
        assert adapter.send.await_count == 1
        callback = {
            "entry": [
                {
                    "changes": [
                        {
                            "field": "messages",
                            "value": {
                                "metadata": {"phone_number_id": "wrong-phone"},
                                "statuses": [
                                    {
                                        "id": "linked-reply-1",
                                        "recipient_id": "15550000001",
                                        "status": "delivered",
                                    }
                                ],
                            },
                        }
                    ]
                }
            ]
        }
        for valid_receiver in (False, True):
            if valid_receiver:
                callback["entry"][0]["changes"][0]["value"]["metadata"]["phone_number_id"] = (
                    "phone-1"
                )
            raw_status = json.dumps(callback).encode()
            assert (await client.post("/webhooks/whatsapp", content=raw_status)).status_code == 401
            signature = "sha256=" + hmac.new(b"app-secret", raw_status, hashlib.sha256).hexdigest()
            status_response = await client.post(
                "/webhooks/whatsapp", content=raw_status, headers={"X-Hub-Signature-256": signature}
            )
            assert status_response.json()["status_updates"] == int(valid_receiver)
            async with factory() as session:
                delivery = await session.scalar(select(OutboundDelivery))
                assert delivery.status == ("delivered" if valid_receiver else "accepted")
        resolved = await runtime.resolve_whatsapp_sender(envelope(tenant, "hello"))
        assert resolved.user_id == owner
        for missing_key in (None, "", "   "):
            settings.internal_api_key = missing_key
            assert (await client.post(path, headers=headers, json=body)).status_code == 503
    await adapter.aclose()
    assert redact_link_codes({"messages": [{"text": code}, {"text": "hello"}]}) == {
        "messages": [{"text": "[redacted linking code]"}, {"text": "hello"}]
    }


@pytest.mark.asyncio
async def test_link_transaction_rollback_and_migration(engine, monkeypatch):  # noqa: F811
    factory, tenant, _, owner, _ = await setup(engine)
    coordinator = ApplicationCoordinator(factory)
    challenge = await issue_challenge(coordinator, tenant, owner, "15550000001")
    message = envelope(tenant, challenge["message"])
    original = Repository.get_or_create_channel_identity

    async def fail_after_insert(self, *args, **kwargs):
        await original(self, *args, **kwargs)
        raise RuntimeError("simulated process failure")

    with monkeypatch.context() as patch:
        patch.setattr(Repository, "get_or_create_channel_identity", fail_after_insert)
        with pytest.raises(RuntimeError, match="simulated"):
            await redeem_challenge(coordinator, message, "rollback")
    async with factory() as session:
        row = await session.get(ChannelLinkChallenge, UUID(challenge["challenge_id"]))
        assert row.consumed_at is None
        assert await session.scalar(select(func.count()).select_from(ChannelIdentity)) == 0
        assert await session.scalar(select(func.count()).select_from(WebhookEvent)) == 0
    assert (
        "is linked" in (await redeem_challenge(coordinator, message, "rollback"))["response_text"]
    )
    migration = importlib.import_module("migrations.versions.0004_channel_link_challenges")

    def migrate(connection):
        with Operations.context(MigrationContext.configure(connection)):
            migration.upgrade()  # Fresh create_all already contains the table.
            migration.downgrade()
            migration.upgrade()

    async with engine.begin() as connection:
        await connection.run_sync(migrate)
