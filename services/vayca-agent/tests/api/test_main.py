from __future__ import annotations

import hashlib
import hmac
import json
from collections.abc import Mapping
from uuid import UUID, uuid4

import httpx
import pytest
from langgraph.types import Command

from vayca_agent.api.dependencies import (
    DEVELOPMENT_TENANT_ID,
    DEVELOPMENT_USER_ID,
    AppContainer,
)
from vayca_agent.api.principal import create_principal_assertion
from vayca_agent.api.schemas import MessageRequest
from vayca_agent.channels.registry import ChannelRegistry
from vayca_agent.channels.whatsapp import WhatsAppChannelAdapter
from vayca_agent.config import Settings
from vayca_agent.domain.events import ExternalEvent
from vayca_agent.domain.messages import IncomingEnvelope
from vayca_agent.main import create_app

TENANT_ID = UUID("11111111-1111-1111-1111-111111111111")
USER_ID = UUID("22222222-2222-2222-2222-222222222222")


@pytest.mark.parametrize("key", ["other-tenant/private.txt", "../private.txt", ""])
def test_message_request_rejects_external_storage_keys(key):
    with pytest.raises(ValueError, match="storage_key is internal"):
        MessageRequest(
            attachments=[{"filename": "file.txt", "content_type": "text/plain", "storage_key": key}]
        )


def test_message_request_rejects_unverified_provider_media_ids():
    with pytest.raises(ValueError, match="verified webhook"):
        MessageRequest(
            provider="whatsapp",
            metadata={"channel_adapter": "whatsapp"},
            attachments=[
                {
                    "filename": "file.jpg",
                    "content_type": "image/jpeg",
                    "external_id": "victim-media-id",
                }
            ],
        )


class FakeCoordinator:
    def __init__(self) -> None:
        self.messages: list[tuple[IncomingEnvelope, str]] = []
        self.events: list[tuple[ExternalEvent, str]] = []
        self.approvals: list[tuple[UUID, UUID, UUID, Command]] = []
        self.webhooks: list[dict[str, object]] = []

    async def process_message(
        self, envelope: IncomingEnvelope, *, thread_id: str
    ) -> Mapping[str, object]:
        self.messages.append((envelope, thread_id))
        return {"status": "completed", "response_text": "ok"}

    async def process_event(self, event: ExternalEvent, *, thread_id: str) -> Mapping[str, object]:
        self.events.append((event, thread_id))
        return {"status": "completed", "event_id": str(event.id)}

    async def get_trip(self, tenant_id: UUID, user_id: UUID, trip_id: UUID) -> Mapping[str, object]:
        return {"tenant_id": str(tenant_id), "user_id": str(user_id), "id": str(trip_id)}

    async def get_telemetry(self, tenant_id, user_id, limit):
        return {"tenant_id": str(tenant_id), "user_id": str(user_id), "limit": limit}

    async def get_agent_run(self, tenant_id, user_id, run_id):
        return {"run": {"id": str(run_id), "tenant_id": str(tenant_id), "user_id": str(user_id)}}

    async def get_agent_metrics(self, tenant_id, user_id, limit):
        return {"tenant_id": str(tenant_id), "user_id": str(user_id), "limit": limit}

    async def get_weather(self, location: str, *, date=None, days: int = 1) -> Mapping[str, object]:
        return {"location": location, "date": date, "days": days}

    async def get_flight_status(
        self, airline_code: str, flight_number: str, departure_date
    ) -> Mapping[str, object]:
        return {
            "flight": f"{airline_code}{flight_number}",
            "departure_date": departure_date,
        }

    async def resume_approval(
        self, tenant_id: UUID, user_id: UUID, approval_id: UUID, resume: Command
    ) -> Mapping[str, object]:
        self.approvals.append((tenant_id, user_id, approval_id, resume))
        return {"status": "resumed"}

    async def process_webhook(
        self,
        *,
        provider: str,
        webhook_id: str,
        payload: Mapping[str, object],
        envelope: IncomingEnvelope,
        thread_id: str,
    ) -> Mapping[str, object]:
        self.webhooks.append(
            {
                "provider": provider,
                "webhook_id": webhook_id,
                "payload": payload,
                "envelope": envelope,
                "thread_id": thread_id,
            }
        )
        return {"accepted": True, "duplicate": len(self.webhooks) > 1}


def headers(
    *, internal_key: str | None = None, principal_secret: str | None = None
) -> dict[str, str]:
    result = {"X-Tenant-ID": str(TENANT_ID), "X-User-ID": str(USER_ID)}
    if internal_key is not None:
        result["X-Internal-API-Key"] = internal_key
    if principal_secret is not None:
        result["X-Vayca-Principal"] = create_principal_assertion(
            tenant_id=TENANT_ID, user_id=USER_ID, secret=principal_secret
        )
    return result


@pytest.fixture
def coordinator() -> FakeCoordinator:
    return FakeCoordinator()


@pytest.fixture
def settings() -> Settings:
    return Settings(app_env="test", internal_api_key="internal-secret")


@pytest.mark.asyncio
async def test_agent_lab_is_basic_auth_and_feature_flagged(coordinator):
    settings = Settings(
        app_env="test",
        admin_username="operator",
        admin_password="secret",
        agent_lab_enabled=True,
    )
    app = create_app(settings=settings, coordinator=coordinator)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        assert (await client.get("/admin/lab")).status_code == 401
        page = await client.get("/admin/lab", auth=("operator", "secret"))
        assert page.status_code == 200
        assert 'class="lab-brand-logo"' in page.text
        assert 'href="/admin/lab/replanning"' in page.text
        assert (
            await client.get("/admin/lab/assets/app.js", auth=("operator", "secret"))
        ).status_code == 200
    settings.agent_lab_enabled = False
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        assert (await client.get("/admin/lab", auth=("operator", "secret"))).status_code == 404


@pytest.mark.asyncio
async def test_telemetry_requires_operator_key_and_scopes_results(coordinator, settings):
    app = create_app(settings=settings, coordinator=coordinator)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        assert (await client.get("/v1/telemetry", headers=headers())).status_code == 401
        response = await client.get(
            "/v1/telemetry?limit=10", headers=headers(internal_key="internal-secret")
        )
        assert response.json() == {
            "tenant_id": str(TENANT_ID),
            "user_id": str(USER_ID),
            "limit": 10,
        }
        assert (
            await client.get(
                "/v1/telemetry?limit=101", headers=headers(internal_key="internal-secret")
            )
        ).status_code == 422
    settings.internal_api_key = None
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        assert (await client.get("/v1/telemetry")).status_code == 503


@pytest.mark.asyncio
async def test_agent_trace_routes_are_operator_scoped(coordinator, settings):
    app = create_app(settings=settings, coordinator=coordinator)
    run_id = uuid4()
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        assert (await client.get(f"/v1/agent-runs/{run_id}", headers=headers())).status_code == 401
        trace = await client.get(
            f"/v1/agent-runs/{run_id}", headers=headers(internal_key="internal-secret")
        )
        metrics = await client.get(
            "/v1/agent-metrics?limit=3", headers=headers(internal_key="internal-secret")
        )
    assert trace.json()["run"]["id"] == str(run_id)
    assert metrics.json()["limit"] == 3


@pytest.mark.asyncio
async def test_routes_normalize_scope_and_resume_with_command(
    coordinator: FakeCoordinator, settings: Settings
) -> None:
    app = create_app(settings=settings, coordinator=coordinator)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        message = await client.post(
            "/v1/messages",
            headers=headers(internal_key="internal-secret"),
            json={
                "text": "hello",
                "conversation_id": "33333333-3333-3333-3333-333333333333",
                "owner_user_id": str(uuid4()),
            },
        )
        event = await client.post(
            "/v1/events",
            headers=headers(internal_key="internal-secret"),
            json={
                "event_type": "flight.delay",
                "external_event_id": "flight-1",
                "payload": {"delay_minutes": 60},
            },
        )
        approval_id = uuid4()
        approval = await client.post(
            f"/v1/approvals/{approval_id}/respond",
            headers=headers(internal_key="internal-secret"),
            json={"decision": "approved", "response": "go"},
        )

    assert message.status_code == 200
    assert event.status_code == 200
    assert approval.status_code == 200
    assert coordinator.messages[0][0].tenant_id == TENANT_ID
    assert coordinator.messages[0][0].user_id == USER_ID
    assert coordinator.messages[0][1] == "33333333-3333-3333-3333-333333333333"
    assert coordinator.events[0][0].user_id == USER_ID
    assert coordinator.approvals[0][3].resume == {"approved": True, "response": "go"}
    assert isinstance(coordinator.approvals[0][3], Command)


@pytest.mark.asyncio
async def test_provider_tool_routes_are_authenticated_and_normalize_queries(
    coordinator: FakeCoordinator, settings: Settings
) -> None:
    app = create_app(settings=settings, coordinator=coordinator)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        weather = await client.get(
            "/api/weather",
            headers=headers(internal_key="internal-secret"),
            params={"location": "Barcelona", "date": "2026-09-04", "days": 2},
        )
        flight = await client.get(
            "/v1/flights/status",
            headers=headers(internal_key="internal-secret"),
            params={"airline": "DL", "flightNumber": "435", "date": "2026-09-04"},
        )
        unauthorized = await client.get("/v1/weather", params={"location": "Paris"})

    assert weather.status_code == 200
    assert weather.json()["location"] == "Barcelona"
    assert weather.json()["date"] == "2026-09-04"
    assert flight.status_code == 200
    assert flight.json()["flight"] == "DL435"
    assert unauthorized.status_code == 401


@pytest.mark.asyncio
async def test_flight_tool_route_returns_structured_not_found() -> None:
    class MissingFlightCoordinator(FakeCoordinator):
        async def get_flight_status(
            self, airline_code: str, flight_number: str, departure_date
        ) -> None:
            del airline_code, flight_number, departure_date
            return None

    settings = Settings(app_env="test")
    app = create_app(settings=settings, coordinator=MissingFlightCoordinator())
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.get(
            "/v1/flights/status",
            headers=headers(),
            params={"airline": "DL", "flightNumber": "435", "date": "2026-09-04"},
        )

    assert response.status_code == 404
    assert response.json()["detail"]["code"] == "FLIGHT_NOT_FOUND"


@pytest.mark.asyncio
async def test_private_routes_require_configured_internal_key(
    coordinator: FakeCoordinator, settings: Settings
) -> None:
    app = create_app(settings=settings, coordinator=coordinator)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.post("/v1/messages", headers=headers(), json={"text": "hello"})
    assert response.status_code == 401
    assert coordinator.messages == []


@pytest.mark.asyncio
async def test_webhooks_verify_normalize_and_return_duplicate_as_200(
    coordinator: FakeCoordinator, settings: Settings
) -> None:
    app = create_app(
        settings=settings,
        coordinator=coordinator,
        loopmessage_verifier=lambda supplied: supplied.get("authorization") == "loop-secret",
    )
    payload = {
        "event": "message_inbound",
        "webhook_id": "delivery-1",
        "message_id": "message-1",
        "contact": "+15555550123",
        "channel": "sms",
        "text": "delay me",
    }
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        first = await client.post(
            "/webhooks/loopmessage",
            headers={**headers(), "Authorization": "loop-secret", "X-Internal-API-Key": "wrong"},
            json=payload,
        )
        second = await client.post(
            "/webhooks/loopmessage",
            headers={**headers(), "Authorization": "loop-secret"},
            json=payload,
        )

    assert first.status_code == 200
    assert second.status_code == 200
    assert coordinator.webhooks[0]["provider"] == "loopmessage"
    assert coordinator.webhooks[0]["envelope"].tenant_id == TENANT_ID
    assert coordinator.webhooks[1]["provider"] == "loopmessage"


@pytest.mark.asyncio
async def test_loopmessage_delivery_status_is_authenticated_and_acknowledged(
    coordinator: FakeCoordinator, settings: Settings
) -> None:
    app = create_app(
        settings=settings,
        coordinator=coordinator,
        loopmessage_verifier=lambda supplied: supplied.get("authorization") == "loop-secret",
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.post(
            "/webhooks/loopmessage",
            headers={"Authorization": "loop-secret"},
            json={"event": "message_delivered", "message_id": "outbound-1"},
        )

    assert response.status_code == 200
    assert response.json() == {
        "accepted": True,
        "ignored": True,
        "event": "message_delivered",
    }
    assert coordinator.webhooks == []


@pytest.mark.asyncio
@pytest.mark.parametrize("environment", ["test", "production"])
async def test_whatsapp_verifies_meta_webhook_and_uses_configured_scope(
    coordinator: FakeCoordinator,
    environment: str,
) -> None:
    settings = Settings(
        _env_file=None,
        app_env=environment,
        internal_api_key=None,
        whatsapp_tenant_id=TENANT_ID,
        whatsapp_user_id=USER_ID,
    )
    adapter = WhatsAppChannelAdapter(
        access_token="access-token",
        phone_number_id="phone-1",
        app_secret="app-secret",
        verify_token="verify-token",
    )
    container = AppContainer(
        settings=settings,
        coordinator=coordinator,
        channel_registry=ChannelRegistry({"whatsapp": adapter}),
    )
    app = create_app(settings=settings, container=container)
    payload = {
        "entry": [
            {
                "changes": [
                    {
                        "field": "messages",
                        "value": {
                            "metadata": {"phone_number_id": "phone-1"},
                            "messages": [
                                {
                                    "id": "wamid-1",
                                    "from": "15555550123",
                                    "timestamp": "1788444000",
                                    "type": "text",
                                    "text": {"body": "Trip photo coming next"},
                                }
                            ],
                        },
                    }
                ]
            }
        ]
    }
    raw_body = json.dumps(payload, separators=(",", ":")).encode()
    signature = "sha256=" + hmac.new(b"app-secret", raw_body, hashlib.sha256).hexdigest()
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            verification = await client.get(
                "/webhooks/whatsapp",
                params={
                    "hub.mode": "subscribe",
                    "hub.verify_token": "verify-token",
                    "hub.challenge": "challenge-1",
                },
            )
            response = await client.post(
                "/webhooks/whatsapp",
                headers={"X-Hub-Signature-256": signature},
                content=raw_body,
            )
    finally:
        await adapter.aclose()

    assert verification.text == "challenge-1"
    assert response.status_code == 200
    assert coordinator.webhooks[0]["provider"] == "whatsapp"
    envelope = coordinator.webhooks[0]["envelope"]
    assert envelope.tenant_id == TENANT_ID
    assert envelope.user_id == USER_ID
    assert coordinator.webhooks[0]["thread_id"] == "15555550123"


@pytest.mark.asyncio
async def test_resend_uses_verified_raw_body_and_requires_svix_id(
    coordinator: FakeCoordinator, settings: Settings
) -> None:
    seen: list[bytes] = []

    def verify(raw_body: bytes, supplied: Mapping[str, str]) -> Mapping[str, object]:
        assert supplied["svix-signature"] == "sig"
        seen.append(raw_body)
        return json.loads(raw_body)

    app = create_app(settings=settings, coordinator=coordinator, resend_verifier=verify)
    raw_body = json.dumps(
        {
            "type": "email.received",
            "data": {"email_id": "email-1", "from": "traveler@example.com"},
        }
    ).encode()
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.post(
            "/webhooks/resend",
            headers={**headers(), "svix-id": "svix-1", "svix-signature": "sig"},
            content=raw_body,
        )

    assert response.status_code == 200
    assert seen == [raw_body]
    assert coordinator.webhooks[0]["provider"] == "resend"


def test_development_scope_defaults_are_stable() -> None:
    assert MessageRequest.model_validate({}).model_dump()
    assert DEVELOPMENT_TENANT_ID != DEVELOPMENT_USER_ID


@pytest.mark.asyncio
@pytest.mark.parametrize("environment", ["staging", "production"])
@pytest.mark.parametrize("key", [None, "", "   "])
async def test_private_routes_fail_closed_without_service_auth(coordinator, environment, key):
    settings = Settings(_env_file=None, app_env=environment, internal_api_key=key)
    app = create_app(settings=settings, coordinator=coordinator)
    requests = [
        ("GET", f"/v1/trips/{uuid4()}", None),
        ("POST", "/v1/messages", {"text": "hello"}),
        ("POST", "/v1/events", {"event_type": "flight.delay", "payload": {}}),
        ("POST", f"/v1/approvals/{uuid4()}/respond", {"decision": "approved"}),
        ("GET", "/v1/weather?location=Paris", None),
        ("GET", "/api/weather?location=Paris", None),
        ("GET", "/v1/flights/status?airline=DL&flightNumber=435&date=2026-09-04", None),
        ("GET", "/api/flights/status?airline=DL&flightNumber=435&date=2026-09-04", None),
    ]
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        for method, path, body in requests:
            response = await client.request(
                method, path, headers=headers(internal_key="forged"), json=body
            )
            assert response.status_code == 503, (path, response.text)
    assert not coordinator.messages and not coordinator.events and not coordinator.approvals


@pytest.mark.asyncio
async def test_production_service_key_required_but_valid_gateway_request_works(coordinator):
    principal_secret = "test-principal-secret"
    app = create_app(
        settings=Settings(
            _env_file=None,
            app_env="production",
            internal_api_key="test-gateway-key",
            internal_principal_secret=principal_secret,
        ),
        coordinator=coordinator,
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        for key in [None, "wrong"]:
            assert (
                await client.get(f"/v1/trips/{uuid4()}", headers=headers(internal_key=key))
            ).status_code == 401
        response = await client.get(
            f"/v1/trips/{uuid4()}",
            headers=headers(internal_key="test-gateway-key", principal_secret=principal_secret),
        )
        assert response.status_code == 200
        assert response.json()["user_id"] == str(USER_ID)


@pytest.mark.asyncio
async def test_production_ignores_forged_identity_headers_without_signed_principal(coordinator):
    principal_secret = "test-principal-secret"
    app = create_app(
        settings=Settings(
            _env_file=None,
            app_env="production",
            internal_api_key="test-gateway-key",
            internal_principal_secret=principal_secret,
        ),
        coordinator=coordinator,
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        forged = await client.get(
            f"/v1/trips/{uuid4()}", headers=headers(internal_key="test-gateway-key")
        )
        valid = await client.get(
            f"/v1/trips/{uuid4()}",
            headers={
                "X-Internal-API-Key": "test-gateway-key",
                "X-Tenant-ID": str(uuid4()),
                "X-User-ID": str(uuid4()),
                "X-Vayca-Principal": create_principal_assertion(
                    tenant_id=TENANT_ID, user_id=USER_ID, secret=principal_secret
                ),
            },
        )
    assert forged.status_code == 401
    assert valid.status_code == 200
    assert valid.json()["tenant_id"] == str(TENANT_ID)
    assert valid.json()["user_id"] == str(USER_ID)
