"""Lab passwords, sessions, revocation and role boundaries use real Postgres."""

import json
import re
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import httpx
import pytest
from fastapi import HTTPException
from pydantic import SecretStr
from sqlalchemy import select, update
from tests.integration.test_postgres_persistence import engine, pytestmark  # noqa: F401

from vayca_agent.config import Settings
from vayca_agent.db.lab_accounts import LabLoginSession, LabMember, LabPasswordChallenge
from vayca_agent.db.lab_runs import LabRun
from vayca_agent.db.session import create_session_factory
from vayca_agent.main import create_app
from vayca_agent.services.lab_auth import (
    COOKIE,
    WORKSPACE_ID,
    LabAuth,
    digest,
    hash_password,
    verify_password,
)


def settings(**overrides: Any) -> Settings:
    values = {
        "app_env": "test",
        "agent_lab_enabled": True,
        "agent_lab_only": True,
        "agent_lab_accounts_enabled": True,
        "agent_lab_owner_email": "owner@example.test",
        "admin_username": "legacy",
        "admin_password": SecretStr("old-admin-password"),
        "agent_lab_base_url": "http://test",
        "public_channel_only": True,
    }
    values.update(overrides)
    return Settings(_env_file=None, **values)


def app_for(factory: Any, config: Settings) -> Any:
    from vayca_agent.api.dependencies import AppContainer

    container = AppContainer(
        settings=config, coordinator=SimpleNamespace(), session_factory=factory
    )
    return create_app(settings=config, container=container)


async def sign_in(client: httpx.AsyncClient, email: str, password: str) -> str:
    response = await client.post(
        "/v1/admin/lab/auth/login", json={"email": email, "password": password}
    )
    assert response.status_code == 200, response.text
    return response.json()["csrf_token"]


@pytest.mark.asyncio
async def test_hosted_accounts_serve_the_evidence_workspace(engine):  # noqa: F811
    factory = create_session_factory(engine)
    config = settings()
    await LabAuth(factory, config).bootstrap(
        "owner@example.test", "owner-password-1234", "old-admin-password"
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app_for(factory, config)), base_url="http://test"
    ) as client:
        csrf = await sign_in(client, "owner@example.test", "owner-password-1234")
        page = await client.get("/admin/lab")
        assert page.status_code == 200
        assert "Make the next version better." in page.text
        assert 'href="#panel-scenarios"' in page.text
        assert 'href="#panel-evaluations"' in page.text
        assert (await client.get("/admin/lab/assets/app.js")).status_code == 200
        assert (await client.get("/admin/lab/replanning")).status_code == 200
        launch = await client.get("/admin/lab/launch")
        assert launch.status_code == 200
        assert 'id="plan-form"' in launch.text
        assert (await client.get("/admin/lab/assets/replanning.js")).status_code == 200
        assert (await client.get("/admin/lab/assets/replanning.css")).status_code == 200
        assert csrf


@pytest.mark.asyncio
async def test_simulation_preview_is_validated_and_submission_uses_same_config(engine):  # noqa: F811
    from vayca_agent.lab.models import Scenario
    from vayca_agent.lab.scenario import validate_scenario

    factory = create_session_factory(engine)
    config = settings()
    await LabAuth(factory, config).bootstrap(
        "owner@example.test", "owner-password-1234", "old-admin-password"
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app_for(factory, config)), base_url="http://test"
    ) as client:
        assert (await client.get("/v1/admin/lab/simulations")).status_code == 401
        csrf = await sign_in(client, "owner@example.test", "owner-password-1234")
        catalog = (await client.get("/v1/admin/lab/simulations")).json()
        assert len(catalog["presets"]) >= 3
        for preset in catalog["presets"]:
            preview = await client.get(
                "/v1/admin/lab/simulations/preview",
                params={"preset_id": preset["id"], "seed": 7, "count": 3},
            )
            assert preview.status_code == 200, preview.text
            data = preview.json()
            for case in data["cases"]:
                validate_scenario(Scenario.model_validate(case["scenario"]))
                assert case["checks"]
            response = await client.post(
                "/v1/admin/lab/runs",
                headers=csrf_headers(csrf),
                json={
                    "kind": "batch",
                    "mode": "offline",
                    "preset_id": preset["id"],
                    "seed": 7,
                    "count": 3,
                },
            )
            assert response.status_code == 202, response.text
            assert response.json()["run"]["configuration"] == data["configuration"]
        for query in ({"preset_id": "invented"}, {"count": 11}):
            assert (
                await client.get("/v1/admin/lab/simulations/preview", params=query)
            ).status_code == 422
        assert (
            await client.post(
                "/v1/admin/lab/runs",
                headers=csrf_headers(csrf),
                json={"kind": "batch", "mode": "offline", "preset_id": "invented"},
            )
        ).status_code == 422
        for path in (
            "/v1/admin/lab/replanning/run",
            "/v1/admin/lab/replanning/batch",
            "/v1/admin/lab/sessions/00000000-0000-0000-0000-000000000000/messages",
        ):
            assert (await client.post(path, headers=csrf_headers(csrf), json={})).status_code == 409


@pytest.mark.asyncio
async def test_member_lands_on_owned_run_center_not_owner_workspace(engine):  # noqa: F811
    factory = create_session_factory(engine)
    config = settings()
    await LabAuth(factory, config).bootstrap(
        "owner@example.test", "owner-password-1234", "old-admin-password"
    )
    await add_member(factory, "member@example.test", "member-password-1234")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app_for(factory, config)), base_url="http://test"
    ) as client:
        await sign_in(client, "member@example.test", "member-password-1234")
        assert (await client.get("/admin/lab")).headers["location"] == "/admin/lab/launch"
        assert (await client.get("/admin/lab/launch")).status_code == 200
        assert (await client.get("/v1/admin/lab/simulations")).status_code == 200
        assert (await client.get("/v1/admin/lab/history")).status_code == 403
        assert (
            await client.get(
                "/v1/admin/lab/sessions/11111111-1111-4111-8111-111111111111/consumer-review"
            )
        ).status_code == 403
        assert (
            await client.post(
                "/v1/admin/lab/sessions/11111111-1111-4111-8111-111111111111/consumer-review/luna",
                json={},
            )
        ).status_code == 403
        assert (await client.post("/v1/admin/lab/mock-webhook", json={})).status_code == 403


def csrf_headers(token: str) -> dict[str, str]:
    return {"X-CSRF-Token": token}


async def add_member(
    factory: Any, email: str, password: str | None, *, role: str = "member", active: bool = True
) -> UUID:
    async with factory() as db, db.begin():
        member = LabMember(
            workspace_id=WORKSPACE_ID,
            email=email,
            role=role,
            active=active,
            password_hash=hash_password(password) if password else None,
        )
        db.add(member)
        await db.flush()
        return member.id


async def add_run(factory: Any, owner_id: UUID, visibility: str, artifacts: dict[str, Any]) -> UUID:
    async with factory() as db, db.begin():
        row = LabRun(
            workspace_id=WORKSPACE_ID,
            owner_id=owner_id,
            visibility=visibility,
            kind="batch",
            mode="offline",
            model=None,
            status="completed",
            configuration={"seed": 7, "count": 1},
            artifacts=artifacts,
            reservation_usd=Decimal("0"),
        )
        db.add(row)
        await db.flush()
        return row.id


@pytest.mark.asyncio
async def test_password_setup_login_revocation_and_throttle(engine):  # noqa: F811
    factory = create_session_factory(engine)
    auth = LabAuth(factory, settings())
    token, signed_in = await auth.bootstrap(
        "OWNER@example.test", "new-password-1234", "old-admin-password"
    )
    assert token not in str(signed_in)
    assert signed_in["member"]["role"] == "owner"
    member_id = signed_in["member"]["id"]
    with pytest.raises(HTTPException) as denied:
        await auth.bootstrap("owner@example.test", "another-password", "old-admin-password")
    assert denied.value.status_code == 409
    await auth.login("owner@example.test", "new-password-1234")
    async with factory() as db, db.begin():
        member = await db.scalar(select(LabMember).where(LabMember.email == "owner@example.test"))
        assert member.password_hash != "new-password-1234"
        assert verify_password("new-password-1234", member.password_hash)
        assert not verify_password("incorrect-password", member.password_hash)
        db.add(
            LabPasswordChallenge(
                member_id=member.id,
                token_hash=digest("reset-token-long-enough"),
                expires_at=datetime.now(UTC) + timedelta(minutes=5),
            )
        )
    await auth.setup("reset-token-long-enough", "replacement-password-123")
    with pytest.raises(HTTPException):
        await auth.setup("reset-token-long-enough", "replacement-password-456")
    async with factory() as db:
        old = await db.scalar(
            select(LabLoginSession).where(LabLoginSession.token_hash == digest(token))
        )
        assert old.revoked_at is not None
        assert str(old.member_id) == member_id
    for _ in range(8):
        with pytest.raises(HTTPException):
            await auth.login("missing@example.test", "not-a-valid-password")
    with pytest.raises(HTTPException) as throttled:
        await auth.login("missing@example.test", "not-a-valid-password")
    assert throttled.value.status_code == 429


@pytest.mark.asyncio
async def test_lab_cookie_csrf_roles_and_legacy_bypass(engine):  # noqa: F811
    from vayca_agent.api.dependencies import AppContainer

    factory = create_session_factory(engine)
    config = settings()
    auth = LabAuth(factory, config)
    await auth.bootstrap("owner@example.test", "owner-password-1234", "old-admin-password")
    async with factory() as db, db.begin():
        db.add(
            LabMember(
                workspace_id=WORKSPACE_ID,
                email="member@example.test",
                role="member",
                active=True,
                password_hash=hash_password("member-password-1234"),
            )
        )
    container = AppContainer(
        settings=config, coordinator=SimpleNamespace(), session_factory=factory
    )
    app = create_app(settings=config, container=container)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        assert (await client.get("/admin/lab")).status_code == 303
        assert (await client.get("/admin/lab/login")).status_code == 200
        assert (
            await client.get("/v1/admin/lab/auth/me", auth=("legacy", "old-admin-password"))
        ).status_code == 401
        cross = await client.post(
            "/v1/admin/lab/auth/login",
            json={"email": "member@example.test", "password": "member-password-1234"},
            headers={"Origin": "https://attacker.test"},
        )
        assert cross.status_code == 403
        response = await client.post(
            "/v1/admin/lab/auth/login",
            json={"email": "member@example.test", "password": "member-password-1234"},
        )
        assert response.status_code == 200
        assert "HttpOnly" in response.headers["set-cookie"]
        assert "password" not in response.text.lower() or "password_set" in response.text
        csrf = response.json()["csrf_token"]
        assert (await client.get("/v1/admin/lab/members")).status_code == 403
        assert (await client.get("/admin/lab/advanced")).status_code == 403
        assert (await client.get("/v1/admin/lab/suites")).status_code == 403
        assert (await client.post("/v1/admin/lab/auth/logout")).status_code == 403
        assert (
            await client.post("/v1/admin/lab/auth/logout", headers={"X-CSRF-Token": csrf})
        ).status_code == 200
        assert (await client.get("/v1/admin/lab/auth/me")).status_code == 401
        await client.post(
            "/v1/admin/lab/auth/login",
            json={"email": "member@example.test", "password": "member-password-1234"},
        )
        async with factory() as db, db.begin():
            await db.execute(
                update(LabMember)
                .where(LabMember.email == "member@example.test")
                .values(active=False)
            )
        assert (await client.get("/v1/admin/lab/auth/me")).status_code == 401


@pytest.mark.asyncio
async def test_lab_center_bootstrap_status_and_model_settings(engine, monkeypatch):  # noqa: F811
    factory = create_session_factory(engine)
    config = settings()
    app = app_for(factory, config)
    secret = "old-admin-password"
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        options = await client.get("/v1/admin/lab/auth/options")
        assert options.status_code == 200
        assert options.json() == {"owner_setup_available": True, "email_available": False}

        invalid = await client.post(
            "/v1/admin/lab/auth/bootstrap",
            json={"email": "owner@example.test", "password": "short", "admin_password": secret},
        )
        assert invalid.status_code == 422
        assert secret not in invalid.text
        assert "short" not in invalid.text

        bootstrapped = await client.post(
            "/v1/admin/lab/auth/bootstrap",
            json={
                "email": "OWNER@example.test",
                "password": "owner-password-1234",
                "admin_password": secret,
            },
        )
        assert bootstrapped.status_code == 200, bootstrapped.text
        csrf = bootstrapped.json()["csrf_token"]
        assert secret not in bootstrapped.text
        assert bootstrapped.json()["member"]["password_set"] is True

        options = await client.get("/v1/admin/lab/auth/options")
        assert options.json()["owner_setup_available"] is False
        status = await client.get("/v1/admin/lab/status")
        assert status.status_code == 200, status.text
        snapshot = status.json()
        monkeypatch.setenv("K_REVISION", "vayca-lab-revision-42")
        snapshot = (await client.get("/v1/admin/lab/status")).json()
        assert snapshot["revision"] == "vayca-lab-revision-42"
        assert snapshot["code_revision"]
        assert snapshot["model"] == snapshot["models"][0]
        assert snapshot["models"] == ["openai:gpt-4o-mini", "openai:gpt-4.1-mini"]
        assert snapshot["live_available"] is False
        assert snapshot["email_available"] is False

        unavailable_invite = await client.post(
            "/v1/admin/lab/members",
            json={"email": "pending@example.test"},
            headers=csrf_headers(csrf),
        )
        assert unavailable_invite.status_code == 503
        assert secret not in unavailable_invite.text

        configured = await client.post(
            "/v1/admin/lab/settings",
            json={"model": " openai:gpt-4.1-mini "},
            headers=csrf_headers(csrf),
        )
        assert configured.status_code == 200
        assert configured.json() == {"model": "openai:gpt-4.1-mini"}
        assert (await client.get("/v1/admin/lab/status")).json()["model"] == "openai:gpt-4.1-mini"


@pytest.mark.asyncio
async def test_lab_sessions_expire_revoke_and_enforce_csrf(engine):  # noqa: F811
    factory = create_session_factory(engine)
    config = settings()
    auth = LabAuth(factory, config)
    await auth.bootstrap("owner@example.test", "owner-password-1234", "old-admin-password")
    member_id = await add_member(factory, "member@example.test", "member-password-1234")
    app = app_for(factory, config)

    async with (
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as owner_client,
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as member_client,
    ):
        owner_csrf = await sign_in(owner_client, "owner@example.test", "owner-password-1234")
        await sign_in(member_client, "member@example.test", "member-password-1234")
        assert (
            await owner_client.post(
                "/v1/admin/lab/settings",
                json={"model": "openai:gpt-4o-mini"},
            )
        ).status_code == 403
        assert (
            await owner_client.post(
                "/v1/admin/lab/settings",
                json={"model": "openai:gpt-4o-mini"},
                headers={**csrf_headers(owner_csrf), "Origin": "https://attacker.test"},
            )
        ).status_code == 403

        revoked = await owner_client.post(
            f"/v1/admin/lab/members/{member_id}/revoke",
            headers=csrf_headers(owner_csrf),
        )
        assert revoked.status_code == 200
        assert (await member_client.get("/v1/admin/lab/auth/me")).status_code == 401

        owner_cookie = owner_client.cookies.get(COOKIE)
        assert owner_cookie
        async with factory() as db, db.begin():
            await db.execute(
                update(LabLoginSession)
                .where(LabLoginSession.token_hash == digest(str(owner_cookie)))
                .values(expires_at=datetime.now(UTC) - timedelta(seconds=1))
            )
        expired = await owner_client.get("/v1/admin/lab/auth/me")
        assert expired.status_code == 401
        assert "owner-password-1234" not in expired.text


@pytest.mark.asyncio
async def test_lab_invite_uses_resend_adapter_without_echoing_setup_token(engine, monkeypatch):  # noqa: F811
    from vayca_agent.channels import resend as resend_module

    sent = []

    class StubResend:
        def __init__(self, *_args, **_kwargs):
            pass

        async def send(self, message):
            sent.append(message)

    monkeypatch.setattr(resend_module, "ResendChannelAdapter", StubResend)
    factory = create_session_factory(engine)
    config = settings(
        resend_api_key=SecretStr("resend-test-key"), resend_from_email="lab@example.test"
    )
    app = app_for(factory, config)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as owner_client:
        bootstrapped = await owner_client.post(
            "/v1/admin/lab/auth/bootstrap",
            json={
                "email": "owner@example.test",
                "password": "owner-password-1234",
                "admin_password": "old-admin-password",
            },
        )
        csrf = bootstrapped.json()["csrf_token"]
        invited = await owner_client.post(
            "/v1/admin/lab/members",
            json={"email": "New.Member@Example.Test"},
            headers=csrf_headers(csrf),
        )
        assert invited.status_code == 200, invited.text
        assert invited.json()["member"]["email"] == "new.member@example.test"
        assert "resend-test-key" not in invited.text
        assert len(sent) == 1
        setup_token = re.search(r"#setup=([A-Za-z0-9_-]+)", sent[0].text).group(1)
        assert setup_token not in invited.text

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as setup_client:
        setup = await setup_client.post(
            "/v1/admin/lab/auth/setup",
            json={"token": setup_token, "password": "member-password-1234"},
        )
        assert setup.status_code == 200, setup.text
        assert setup.json()["member"]["password_set"] is True
        assert (await setup_client.get("/v1/admin/lab/auth/me")).status_code == 200

    async with factory() as db:
        challenge = await db.scalar(
            select(LabPasswordChallenge).order_by(LabPasswordChallenge.created_at.desc())
        )
        assert challenge.consumed_at is not None


@pytest.mark.asyncio
async def test_lab_runs_authorize_personal_team_and_download_worker_artifacts(engine):  # noqa: F811
    factory = create_session_factory(engine)
    config = settings(public_channel_only=False)
    app = app_for(factory, config)
    artifacts = {
        "cost": None,
        "view": {"mode": "mock"},
        "files": {
            "report.md": "# Batch report\n",
            "trace.jsonl": [{"kind": "run.completed", "status": "completed"}],
            "generator.json": {"schema": "vayca-lab-generator-run.v1", "config": {"seed": 7}},
            "fixtures/case-1.json": {"case_id": "case-1", "fixture": "operator-only"},
            "expectations/case-1.json": {"case_id": "case-1", "expected": {"passed": True}},
        },
    }
    owner_auth = LabAuth(factory, config)
    _, owner_payload = await owner_auth.bootstrap(
        "owner@example.test", "owner-password-1234", "old-admin-password"
    )
    owner_id = UUID(owner_payload["member"]["id"])
    member_id = await add_member(factory, "member@example.test", "member-password-1234")
    owner_personal = await add_run(factory, owner_id, "personal", artifacts)
    member_team = await add_run(factory, member_id, "team", artifacts)
    member_personal = await add_run(factory, member_id, "personal", artifacts)

    async with (
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as owner_client,
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as member_client,
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as guest_client,
    ):
        owner_csrf = await sign_in(owner_client, "owner@example.test", "owner-password-1234")
        member_csrf = await sign_in(member_client, "member@example.test", "member-password-1234")

        created = await owner_client.post(
            "/v1/admin/lab/runs",
            json={"kind": "replanning", "mode": "offline"},
            headers=csrf_headers(owner_csrf),
        )
        assert created.status_code == 202, created.text
        created_id = created.json()["run"]["id"]
        assert created.json()["worker_trigger"] == "not_configured"

        owner_runs = (await owner_client.get("/v1/admin/lab/runs?scope=all")).json()["runs"]
        assert {run["id"] for run in owner_runs} >= {
            str(owner_personal),
            str(member_team),
            str(member_personal),
            created_id,
        }
        member_runs = (await member_client.get("/v1/admin/lab/runs?scope=all")).json()["runs"]
        assert {run["id"] for run in member_runs} == {str(member_team), str(member_personal)}
        assert (await member_client.get(f"/v1/admin/lab/runs/{owner_personal}")).status_code == 404
        assert (await member_client.get(f"/v1/admin/lab/runs/{member_team}")).status_code == 200
        assert (
            await member_client.post(
                f"/v1/admin/lab/runs/{member_personal}/visibility",
                json={"visibility": "team"},
            )
        ).status_code == 403
        assert (
            await member_client.post(
                f"/v1/admin/lab/runs/{member_personal}/visibility",
                json={"visibility": "team"},
                headers=csrf_headers(member_csrf),
            )
        ).status_code == 200

        report = await owner_client.get(f"/v1/admin/lab/runs/{owner_personal}/artifacts/report.md")
        assert report.status_code == 200
        assert report.text == "# Batch report\n"
        generator = await owner_client.get(
            f"/v1/admin/lab/runs/{owner_personal}/artifacts/generator.json"
        )
        assert generator.status_code == 200
        assert generator.json()["config"]["seed"] == 7
        full = await owner_client.get(
            f"/v1/admin/lab/runs/{owner_personal}/artifacts/artifacts.json"
        )
        assert full.status_code == 200
        assert full.json()["files"]["fixtures/case-1.json"]["fixture"] == "operator-only"
        trace = await owner_client.get(f"/v1/admin/lab/runs/{owner_personal}/artifacts/trace.jsonl")
        assert json.loads(trace.text)["kind"] == "run.completed"
        run_json = await owner_client.get(f"/v1/admin/lab/runs/{owner_personal}/artifacts/run.json")
        assert run_json.status_code == 200
        assert "artifacts" not in run_json.json()
        assert (
            await member_client.get(f"/v1/admin/lab/runs/{member_team}/artifacts/artifacts.json")
        ).status_code == 200
        assert (
            await guest_client.get(f"/v1/admin/lab/runs/{owner_personal}/artifacts/artifacts.json")
        ).status_code == 401
