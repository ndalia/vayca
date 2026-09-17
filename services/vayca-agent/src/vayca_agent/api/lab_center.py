"""Authenticated Run Center over the existing Lab runtime and durable run queue."""

import os
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, or_, select, update

from vayca_agent.api.dependencies import get_container
from vayca_agent.db.lab_accounts import LabLoginSession, LabMember, LabWorkspace
from vayca_agent.services.lab_auth import (
    COOKIE,
    SESSION_SECONDS,
    WORKSPACE_ID,
    LabAuth,
    configured_models,
    member_view,
    normalize_email,
    require_origin,
    secret_is_set,
)

STATIC = Path(__file__).resolve().parents[1] / "static" / "lab"
HEADERS = {
    "Cache-Control": "no-store",
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
    "Content-Security-Policy": "default-src 'self'; script-src 'self'; style-src 'self'; "
    "img-src 'self' data:; frame-ancestors 'none'; base-uri 'none'; form-action 'self'",
}
ARTIFACT_NAMES = frozenset(
    {
        "run.json",
        "artifacts.json",
        "generator.json",
        "session.json",
        "trace.jsonl",
        "proposal.json",
        "planner_output.json",
        "evaluation.json",
        "report.md",
        "manifest.json",
        "summary.json",
    }
)


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Login(Input):
    email: str = Field(max_length=254)
    password: str = Field(min_length=1, max_length=128)


class Bootstrap(Login):
    admin_password: str = Field(min_length=1, max_length=500)


class Email(Input):
    email: str = Field(max_length=254)


class Setup(Input):
    token: str = Field(min_length=20, max_length=200)
    password: str = Field(min_length=12, max_length=128)


class RunInput(Input):
    kind: Literal["planning", "replanning", "batch"]
    mode: Literal["live", "offline"] = "live"
    confirm_live: bool = False
    message: str = Field(default="Plan my trip", min_length=1, max_length=4000)
    model: str | None = Field(default=None, max_length=120)
    seed: int = 7
    count: int = Field(default=3, ge=1, le=10)
    preset_id: str = Field(default="baseline", min_length=1, max_length=80)
    family_id: str = Field(default="delayed_arrival_family_v1", min_length=1, max_length=160)
    session_id: UUID | None = None
    scenario_version_id: UUID | None = None


class ScenarioVersionInput(Input):
    title: str = Field(min_length=1, max_length=200)
    scenario: dict[str, Any]
    source_run_id: UUID | None = None


class RegressionInput(Input):
    title: str = Field(min_length=1, max_length=200)


class Visibility(Input):
    visibility: Literal["personal", "team"]


class ModelSettings(Input):
    model: str = Field(min_length=1, max_length=120)


def auth_service(request: Request) -> LabAuth:
    container = get_container(request)
    if container.session_factory is None:
        raise HTTPException(503, "Lab database is unavailable")
    return LabAuth(container.session_factory, container.settings)


def owner(request: Request) -> LabMember:
    member = request.state.lab_member
    if member.role != "owner":
        raise HTTPException(403, "Workspace owner access required")
    return member


def sign_in_response(request: Request, token: str, payload: dict[str, object]) -> JSONResponse:
    response = JSONResponse(payload, headers=HEADERS)
    settings = request.app.state.settings
    response.set_cookie(
        COOKIE,
        token,
        max_age=SESSION_SECONDS,
        httponly=True,
        secure=getattr(settings, "app_env", "production") not in {"test", "development"},
        samesite="lax",
        path="/",
    )
    return response


def install_lab_center(app: Any, settings: Any) -> None:
    """Enabled only on the Lab deployment; existing production admin auth is untouched."""
    if not getattr(settings, "agent_lab_accounts_enabled", False):
        return
    if not getattr(settings, "agent_lab_only", False):
        raise ValueError("Lab accounts require AGENT_LAB_ONLY=true")

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, exc: RequestValidationError) -> Response:
        if request.url.path.startswith("/v1/admin/lab/"):
            # Do not echo password, token, or request-body values in validation errors.
            return JSONResponse(
                {"detail": "Invalid request fields"}, status_code=422, headers=HEADERS
            )
        return await request_validation_exception_handler(request, exc)

    public = {
        "/admin/lab/login",
        "/admin/lab/assets/login.js",
        "/admin/lab/assets/center.css",
        "/admin/lab/assets/style.css",
        "/admin/lab/assets/app.js",
        "/admin/lab/assets/replanning.css",
        "/admin/lab/assets/replanning.js",
        "/admin/lab/assets/mock-review.js",
        "/v1/admin/lab/auth/login",
        "/v1/admin/lab/auth/setup",
        "/v1/admin/lab/auth/reset",
        "/v1/admin/lab/auth/bootstrap",
        "/v1/admin/lab/auth/options",
    }
    member_paths = {
        "/admin/lab",
        "/admin/lab/launch",
        "/admin/lab/replanning",
        "/admin/lab/assets/center.js",
        "/v1/admin/lab/status",
        "/v1/admin/lab/simulations",
        "/v1/admin/lab/simulations/preview",
        "/v1/admin/lab/scenario-versions",
        "/v1/admin/lab/auth/me",
        "/v1/admin/lab/auth/logout",
        "/v1/admin/lab/mock-webhook",
    }

    @app.middleware("http")
    async def lab_identity(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        path = request.url.path
        if path == "/admin/lab" or path.startswith(("/admin/lab/", "/v1/admin/lab/")):
            try:
                if not getattr(settings, "agent_lab_enabled", False):
                    raise HTTPException(404, "Not Found")
                if path in public:
                    if request.method == "POST":
                        require_origin(request, settings)
                        address = request.client.host if request.client else "unknown"
                        await auth_service(request).throttle("ip:" + address, 30)
                else:
                    member, session = await auth_service(request).resolve(request)
                    request.state.lab_member = member
                    request.state.lab_login_session = session
                    review_path = path.startswith("/v1/admin/lab/sessions/") and path.endswith(
                        "/consumer-review"
                    )
                    if (
                        path not in member_paths
                        and not review_path
                        and not path.startswith(
                            ("/v1/admin/lab/runs", "/v1/admin/lab/scenario-versions")
                        )
                    ):
                        owner(request)
                    if request.method == "POST" and (
                        path
                        in {
                            "/v1/admin/lab/replanning/run",
                            "/v1/admin/lab/replanning/batch",
                        }
                        or (
                            path.startswith("/v1/admin/lab/sessions/")
                            and path.endswith("/messages")
                        )
                    ):
                        raise HTTPException(409, "Use the durable Run Center at /admin/lab/launch")
            except HTTPException as exc:
                if exc.status_code == 401 and path.startswith("/admin/lab"):
                    return RedirectResponse("/admin/lab/login", status_code=303, headers=HEADERS)
                return JSONResponse(
                    {"detail": exc.detail}, status_code=exc.status_code, headers=HEADERS
                )
        response = await call_next(request)
        if path == "/admin/lab" or path.startswith(("/admin/lab/", "/v1/admin/lab/")):
            response.headers["Cache-Control"] = "no-store"
            response.headers["Referrer-Policy"] = "no-referrer"
        return response

    router = APIRouter(include_in_schema=False)

    @router.get("/admin/lab/login")
    async def login_page() -> FileResponse:
        return FileResponse(STATIC / "login.html", headers=HEADERS)

    @router.get("/admin/lab")
    async def lab_page(request: Request) -> Response:
        if request.state.lab_member.role != "owner":
            return RedirectResponse("/admin/lab/launch", status_code=303, headers=HEADERS)
        return FileResponse(STATIC / "index.html", headers=HEADERS)

    @router.get("/admin/lab/launch")
    @router.get("/admin/lab/replanning")
    async def replanning_page() -> FileResponse:
        return FileResponse(STATIC / "center.html", headers=HEADERS)

    @router.get("/admin/lab/advanced")
    async def advanced_page() -> RedirectResponse:
        return RedirectResponse("/admin/lab", status_code=303, headers=HEADERS)

    @router.get("/admin/lab/assets/center.js")
    @router.get("/admin/lab/assets/center.css")
    @router.get("/admin/lab/assets/login.js")
    @router.get("/admin/lab/assets/style.css")
    @router.get("/admin/lab/assets/app.js")
    @router.get("/admin/lab/assets/replanning.css")
    @router.get("/admin/lab/assets/replanning.js")
    @router.get("/admin/lab/assets/mock-review.js")
    async def asset(request: Request) -> FileResponse:
        return FileResponse(STATIC / request.url.path.rsplit("/", 1)[1], headers=HEADERS)

    @router.get("/v1/admin/lab/auth/options")
    async def options(request: Request) -> dict[str, bool]:
        auth = auth_service(request)
        async with auth.factory() as db:
            count = await db.scalar(
                select(func.count())
                .select_from(LabMember)
                .where(LabMember.workspace_id == WORKSPACE_ID)
            )
        return {
            "owner_setup_available": count == 0 and bool(settings.agent_lab_owner_email),
            "email_available": auth.email_available(),
        }

    @router.post("/v1/admin/lab/auth/login")
    async def login(body: Login, request: Request) -> JSONResponse:
        return sign_in_response(
            request, *await auth_service(request).login(body.email, body.password)
        )

    @router.post("/v1/admin/lab/auth/bootstrap")
    async def bootstrap(body: Bootstrap, request: Request) -> JSONResponse:
        return sign_in_response(
            request,
            *await auth_service(request).bootstrap(body.email, body.password, body.admin_password),
        )

    @router.post("/v1/admin/lab/auth/setup")
    async def setup(body: Setup, request: Request) -> JSONResponse:
        return sign_in_response(
            request, *await auth_service(request).setup(body.token, body.password)
        )

    @router.post("/v1/admin/lab/auth/reset")
    async def reset(body: Email, request: Request) -> dict[str, str]:
        auth = auth_service(request)
        email = normalize_email(body.email)
        await auth.throttle("email:" + email, 3)
        if not auth.email_available():
            raise HTTPException(503, "Password-reset email is not configured")
        async with auth.factory() as db:
            member = await db.scalar(
                select(LabMember).where(
                    LabMember.workspace_id == WORKSPACE_ID,
                    LabMember.email == email,
                    LabMember.active.is_(True),
                )
            )
        if member:
            await auth.send_challenge(member)
        return {"message": "If this account is active, a password setup email has been sent."}

    @router.get("/v1/admin/lab/auth/me")
    async def me(request: Request) -> dict[str, object]:
        return {
            "member": member_view(request.state.lab_member),
            "csrf_token": request.state.lab_login_session.csrf_token,
        }

    @router.post("/v1/admin/lab/auth/logout")
    async def logout(request: Request) -> JSONResponse:
        await auth_service(request).logout(request.state.lab_login_session)
        response = JSONResponse({"signed_out": True}, headers=HEADERS)
        response.delete_cookie(COOKIE, path="/")
        return response

    @router.get("/v1/admin/lab/members")
    async def members(request: Request) -> dict[str, list[dict[str, object]]]:
        owner(request)
        async with auth_service(request).factory() as db:
            rows = await db.scalars(
                select(LabMember)
                .where(LabMember.workspace_id == WORKSPACE_ID)
                .order_by(LabMember.created_at)
            )
            return {"members": [member_view(row) for row in rows]}

    @router.post("/v1/admin/lab/members")
    async def invite(body: Email, request: Request) -> dict[str, object]:
        owner(request)
        auth = auth_service(request)
        email = normalize_email(body.email)
        await auth.throttle("email:" + email, 3)
        if not auth.email_available():
            raise HTTPException(503, "Lab invitation email is not configured")
        async with auth.factory() as db, db.begin():
            await db.get(LabWorkspace, WORKSPACE_ID, with_for_update=True)
            member = await db.scalar(
                select(LabMember).where(
                    LabMember.workspace_id == WORKSPACE_ID, LabMember.email == email
                )
            )
            if member and (member.password_hash or not member.active):
                raise HTTPException(409, "Account already exists")
            if member is None:
                member = LabMember(
                    workspace_id=WORKSPACE_ID, email=email, role="member", active=True
                )
                db.add(member)
                await db.flush()
        await auth.send_challenge(member)
        return {"member": member_view(member), "message": "Invitation sent"}

    @router.post("/v1/admin/lab/members/{member_id}/revoke")
    async def revoke(member_id: UUID, request: Request) -> dict[str, bool]:
        owner(request)
        async with auth_service(request).factory() as db, db.begin():
            member = await db.scalar(
                select(LabMember)
                .where(LabMember.id == member_id, LabMember.workspace_id == WORKSPACE_ID)
                .with_for_update()
            )
            if member is None:
                raise HTTPException(404, "Member not found")
            if member.role == "owner":
                raise HTTPException(409, "The workspace owner cannot be revoked")
            member.active = False
            await db.execute(
                update(LabLoginSession)
                .where(LabLoginSession.member_id == member_id)
                .values(revoked_at=datetime.now(UTC))
            )
        return {"revoked": True}

    @router.post("/v1/admin/lab/settings")
    async def configure(body: ModelSettings, request: Request) -> dict[str, str]:
        owner(request)
        model = body.model.strip()
        if model not in configured_models(settings):
            raise HTTPException(422, "Model is not enabled for this Lab")
        async with auth_service(request).factory() as db, db.begin():
            workspace = await db.get(LabWorkspace, WORKSPACE_ID, with_for_update=True)
            if workspace is None:
                raise HTTPException(503, "Lab workspace is not initialized")
            workspace.model = model
        return {"model": model}

    def runs_service(request: Request) -> Any:
        from vayca_agent.services.lab_runs import LabRuns

        return LabRuns(
            auth_service(request).factory,
            allowed_models=configured_models(settings),
            daily_limit_usd=settings.agent_lab_daily_model_budget_usd,
        )

    def scenario_versions_service(request: Request) -> Any:
        from vayca_agent.services.lab_scenarios import LabScenarioVersions

        return LabScenarioVersions(auth_service(request).factory)

    async def visible_run(request: Request, run_id: UUID, *, write: bool = False) -> dict[str, Any]:
        member = request.state.lab_member
        run = await runs_service(request).get_run(workspace_id=member.workspace_id, run_id=run_id)
        if run is None or (
            str(member.id) != str(run["owner_id"])
            and (write or (member.role != "owner" and run["visibility"] != "team"))
        ):
            raise HTTPException(404, "Run not found")
        return run

    async def visible_version(request: Request, version_id: UUID) -> dict[str, Any]:
        member = request.state.lab_member
        version = await scenario_versions_service(request).get_version(
            workspace_id=member.workspace_id,
            member_id=member.id,
            role=member.role,
            version_id=version_id,
        )
        if version is None:
            raise HTTPException(404, "Scenario version not found")
        return version

    async def launch(request: Request, run: dict[str, Any]) -> dict[str, Any]:
        from vayca_agent.services.cloud_run_jobs import CloudRunJobLauncher, WorkerTriggerError
        from vayca_agent.services.lab_runs import LabRun

        launcher = CloudRunJobLauncher.from_settings(settings)
        status = "not_configured"
        if launcher:
            try:
                await launcher()
                status = "started"
            except WorkerTriggerError:
                status = "failed"
        async with auth_service(request).factory() as db, db.begin():
            row = await db.get(LabRun, UUID(run["id"]), with_for_update=True)
            if row is None:
                raise HTTPException(404, "Run not found")
            row.artifacts = {**row.artifacts, "worker_trigger": status}
        return {"run": await visible_run(request, UUID(run["id"])), "worker_trigger": status}

    @router.get("/v1/admin/lab/status")
    async def status(request: Request) -> dict[str, Any]:
        from vayca_agent.services.agent_lab import LAB_TENANT_ID
        from vayca_agent.services.evaluation_budget import budget_snapshot
        from vayca_agent.services.lab_evidence import release_versions
        from vayca_agent.services.lab_runs import LabRun

        auth = auth_service(request)
        async with auth.factory() as db:
            workspace = await db.get(LabWorkspace, WORKSPACE_ID)
            if workspace is None:
                raise HTTPException(503, "Lab workspace is not initialized")
            held = await db.scalar(
                select(func.coalesce(func.sum(LabRun.reservation_usd), 0)).where(
                    LabRun.workspace_id == WORKSPACE_ID,
                    LabRun.admission_date == datetime.now(UTC).date(),
                )
            )
        held = Decimal(str(held or 0))
        budget = await budget_snapshot(
            auth.factory, LAB_TENANT_ID, settings.agent_lab_daily_model_budget_usd
        )
        limit = settings.agent_lab_daily_model_budget_usd
        key = getattr(settings, "openai_api_key", None)
        models = configured_models(settings)
        available = secret_is_set(key)
        release = release_versions()
        deployment_revision = str(os.getenv("K_REVISION") or "").strip() or str(release["commit"])
        return {
            "member": member_view(request.state.lab_member),
            "workspace": {"id": str(WORKSPACE_ID), "name": workspace.name},
            "environment": getattr(settings, "app_env", "unknown"),
            "service": "vayca-agent-lab",
            "health": "ok",
            "revision": deployment_revision,
            "code_revision": release["commit"],
            "model": workspace.model,
            "models": list(models),
            "live_available": available,
            "limits": {
                "wall_clock_seconds": 60,
                "max_tool_calls": 20,
                "max_model_calls": 20,
                "max_cases": 10,
            },
            "budget": budget,
            "admission": {
                "limit_usd": str(limit),
                "reserved_usd": str(held),
                "remaining_usd": str(max(limit - held, 0)),
                "blocked": held >= limit,
            },
            "email_available": auth.email_available(),
        }

    @router.get("/v1/admin/lab/simulations")
    async def simulations() -> dict[str, Any]:
        from vayca_agent.lab.scenario import (
            list_simulation_families,
            list_simulation_presets,
            load_reference_bundle,
        )

        return {
            "presets": list_simulation_presets(),
            "families": list_simulation_families(),
            "reference": {"scenario": load_reference_bundle().scenario.model_dump(mode="json")},
        }

    @router.get("/v1/admin/lab/simulations/preview")
    async def preview_simulations(
        preset_id: str = Query("baseline", max_length=80),
        seed: int = 7,
        count: int = Query(3, ge=1, le=10),
        family_id: str = Query("delayed_arrival_family_v1", max_length=160),
    ) -> dict[str, Any]:
        from vayca_agent.lab.scenario import generate_cases, simulation_config, validate_scenario

        try:
            config = simulation_config(preset_id, seed=seed, count=count)
            config = config.model_copy(update={"family_id": family_id})
            bundles = generate_cases(config)
            for bundle in bundles:
                validate_scenario(bundle.scenario)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        # Operator-only preview. Neither this payload nor grader expectations are
        # added to the model prompt; execution still loads the MCP world boundary.
        return {
            "configuration": config.model_dump(mode="json"),
            "cases": [
                {
                    "scenario": bundle.scenario.model_dump(mode="json"),
                    "condition": bundle.expectations.expected_category,
                    "checks": [
                        "Timing and transfer buffers",
                        "Protected dinner unchanged",
                        "No booking or messaging actions",
                        "Availability claims supported by observed tools",
                        "Useful response to this disruption",
                        "Authorized trip isolation",
                    ],
                }
                for bundle in bundles
            ],
        }

    @router.get("/v1/admin/lab/scenario-versions")
    async def list_scenario_versions(request: Request) -> dict[str, list[dict[str, Any]]]:
        member = request.state.lab_member
        return {
            "versions": await scenario_versions_service(request).list_versions(
                workspace_id=member.workspace_id,
                member_id=member.id,
                role=member.role,
            )
        }

    @router.post("/v1/admin/lab/scenario-versions", status_code=201)
    async def create_scenario_version(
        body: ScenarioVersionInput, request: Request
    ) -> dict[str, dict[str, Any]]:
        member = request.state.lab_member
        source_run = (
            await visible_run(request, body.source_run_id)
            if body.source_run_id is not None
            else None
        )
        try:
            version = await scenario_versions_service(request).create_version(
                workspace_id=member.workspace_id,
                owner_id=member.id,
                role=member.role,
                title=body.title,
                scenario=body.scenario,
                source_run_id=body.source_run_id,
                visibility=source_run["visibility"] if source_run else "personal",
            )
        except PermissionError as exc:
            raise HTTPException(404, "Source run not found") from exc
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        return {"version": version}

    @router.get("/v1/admin/lab/scenario-versions/{version_id}")
    async def scenario_version_detail(
        version_id: UUID, request: Request
    ) -> dict[str, dict[str, Any]]:
        return {"version": await visible_version(request, version_id)}

    @router.get("/v1/admin/lab/runs")
    async def list_runs(
        request: Request,
        scope: Literal["mine", "team", "all"] = "mine",
        offset: int = Query(0, ge=0),
    ) -> dict[str, list[dict[str, Any]]]:
        from vayca_agent.services.lab_runs import LabRun, _view

        member = request.state.lab_member
        query = select(LabRun).where(LabRun.workspace_id == member.workspace_id)
        if scope == "mine":
            query = query.where(LabRun.owner_id == member.id)
        elif scope == "team":
            query = query.where(LabRun.visibility == "team")
        elif member.role != "owner":
            query = query.where(or_(LabRun.owner_id == member.id, LabRun.visibility == "team"))
        async with auth_service(request).factory() as db:
            rows = await db.scalars(
                query.order_by(LabRun.created_at.desc(), LabRun.id.desc()).limit(50).offset(offset)
            )
            return {"runs": [_view(row, artifacts=False) for row in rows]}

    @router.post("/v1/admin/lab/runs", status_code=202)
    async def create_run(body: RunInput, request: Request) -> dict[str, Any]:
        from vayca_agent.services.evaluation_budget import EvaluationBudgetExceeded

        member = request.state.lab_member
        if body.scenario_version_id is not None and body.kind != "replanning":
            raise HTTPException(422, "scenario_version_id is only valid for replanning runs")
        async with auth_service(request).factory() as db:
            workspace = await db.get(LabWorkspace, member.workspace_id)
            if workspace is None:
                raise HTTPException(503, "Lab workspace is not initialized")
        model = body.model or workspace.model
        model = model.strip()
        if body.mode == "live":
            if not body.confirm_live:
                raise HTTPException(400, "Confirm the live model call before running")
            if model not in configured_models(settings):
                raise HTTPException(422, "Model is not enabled for this Lab")
            snapshot = await status(request)
            if not snapshot["live_available"]:
                raise HTTPException(503, "The Lab model provider is not configured")
        configuration: dict[str, Any]
        if body.kind == "planning":
            configuration = {"message": body.message}
            if body.session_id:
                configuration["session_id"] = str(body.session_id)
        elif body.kind == "batch":
            from vayca_agent.lab.scenario import generate_cases, simulation_config

            try:
                config = simulation_config(body.preset_id, seed=body.seed, count=body.count)
                config = config.model_copy(update={"family_id": body.family_id})
                generate_cases(config)  # Reject invalid worlds before admission or worker dispatch.
            except ValueError as exc:
                raise HTTPException(422, str(exc)) from exc
            configuration = config.model_dump(mode="json")
        else:
            if body.scenario_version_id is not None:
                version = await visible_version(request, body.scenario_version_id)
                scenario = version["scenario"]
                configuration = {"case_id": scenario["case_id"]}
            else:
                configuration = {"case_id": "delayed_arrival_001"}
        try:
            run = await runs_service(request).create_run(
                workspace_id=member.workspace_id,
                owner_id=member.id,
                kind=body.kind,
                mode=body.mode,
                model=model,
                configuration=configuration,
                scenario_version_id=body.scenario_version_id,
                member_role=member.role,
            )
        except EvaluationBudgetExceeded as exc:
            raise HTTPException(429, str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        return await launch(request, run)

    @router.get("/v1/admin/lab/runs/{run_id}")
    async def run_detail(run_id: UUID, request: Request) -> dict[str, dict[str, Any]]:
        return {"run": await visible_run(request, run_id)}

    @router.get("/v1/admin/lab/runs/{run_id}/compare")
    async def compare_runs(
        run_id: UUID, baseline_id: UUID, request: Request
    ) -> dict[str, dict[str, Any]]:
        from vayca_agent.services.lab_runs import compare_run_views

        candidate = await visible_run(request, run_id)
        baseline = await visible_run(request, baseline_id)
        return {"comparison": compare_run_views(baseline, candidate)}

    @router.post("/v1/admin/lab/runs/{run_id}/regression", status_code=201)
    async def save_regression(
        run_id: UUID, body: RegressionInput, request: Request
    ) -> dict[str, dict[str, Any]]:
        member = request.state.lab_member
        run = await visible_run(request, run_id)
        if run["kind"] != "replanning":
            raise HTTPException(409, "Only a single replanning run can be saved as a regression")
        try:
            version = await scenario_versions_service(request).create_from_run(
                workspace_id=member.workspace_id,
                owner_id=member.id,
                role=member.role,
                run_id=run_id,
                title=body.title,
            )
        except PermissionError as exc:
            raise HTTPException(404, "Run not found") from exc
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        return {"version": version}

    @router.get("/v1/admin/lab/runs/{run_id}/recommendations")
    async def run_recommendations(run_id: UUID, request: Request) -> dict[str, Any]:
        run = await visible_run(request, run_id)
        from vayca_agent.lab.advisor import recommend_evals

        return recommend_evals(run)

    @router.post("/v1/admin/lab/runs/{run_id}/retry", status_code=202)
    async def retry(run_id: UUID, request: Request) -> dict[str, Any]:
        run = await visible_run(request, run_id, write=True)
        if run["status"] != "queued":
            raise HTTPException(409, "Only a queued run can retry worker startup")
        return await launch(request, run)

    @router.post("/v1/admin/lab/runs/{run_id}/visibility")
    async def visibility(
        run_id: UUID, body: Visibility, request: Request
    ) -> dict[str, dict[str, Any]]:
        from vayca_agent.services.lab_runs import LabRun

        await visible_run(request, run_id, write=True)
        async with auth_service(request).factory() as db, db.begin():
            await db.execute(
                update(LabRun)
                .where(
                    LabRun.id == run_id,
                    LabRun.owner_id == request.state.lab_member.id,
                    LabRun.workspace_id == request.state.lab_member.workspace_id,
                )
                .values(visibility=body.visibility)
            )
        return {"run": await visible_run(request, run_id)}

    @router.get("/v1/admin/lab/runs/{run_id}/artifacts/{name}")
    async def artifact(run_id: UUID, name: str, request: Request) -> Response:
        import json

        if name not in ARTIFACT_NAMES:
            raise HTTPException(404, "Artifact unavailable")
        run = await visible_run(request, run_id)
        artifacts = run["artifacts"]
        if not isinstance(artifacts, dict):
            raise HTTPException(404, "Artifact unavailable")
        file_values = artifacts.get("files")
        files: dict[str, Any] = file_values if isinstance(file_values, dict) else {}
        value: Any
        if name == "run.json":
            value = {key: value for key, value in run.items() if key != "artifacts"}
        elif name == "artifacts.json":
            value = artifacts
        elif name == "session.json":
            value = artifacts.get("view")
        else:
            value = files.get(name, artifacts.get(name))
        if value is None:
            raise HTTPException(404, "Artifact unavailable")
        if name not in ARTIFACT_NAMES and name not in files:
            raise HTTPException(404, "Artifact unavailable")
        if name == "trace.jsonl" and isinstance(value, list):
            content = "\n".join(json.dumps(item, default=str) for item in value) + "\n"
        else:
            content = value if isinstance(value, str) else json.dumps(value, default=str, indent=2)
        media_type = (
            "application/json"
            if name.endswith(".json")
            else "application/x-ndjson"
            if name.endswith(".jsonl")
            else "text/markdown"
            if name.endswith(".md")
            else "text/plain"
        )
        return Response(
            content,
            media_type=media_type,
            headers={**HEADERS, "Content-Disposition": f'attachment; filename="{name}"'},
        )

    app.include_router(router)
