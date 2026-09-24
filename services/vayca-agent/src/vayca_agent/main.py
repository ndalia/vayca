"""FastAPI entrypoint for the VAYCA agent service."""

from __future__ import annotations

import asyncio
import base64
import importlib
import inspect
import json
import secrets
import time
from collections.abc import AsyncIterator, Callable, Mapping
from contextlib import asynccontextmanager, suppress
from datetime import date, datetime, timedelta
from enum import Enum
from pathlib import Path
from typing import Any, NoReturn
from uuid import UUID, uuid4

from fastapi import Depends, FastAPI, HTTPException, Query, Request, status
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from langgraph.types import Command

from vayca_agent.api.dependencies import (
    DEVELOPMENT_TENANT_ID,
    DEVELOPMENT_USER_ID,
    AppContainer,
    ApplicationCoordinator,
    RequestScope,
    get_container,
)
from vayca_agent.api.principal import PrincipalAssertionError, verify_principal_assertion
from vayca_agent.api.schemas import (
    AccessSessionRequest,
    AgentLabApprovalRequest,
    AgentLabCalibrationRequest,
    AgentLabCandidateDecisionRequest,
    AgentLabComparisonRequest,
    AgentLabEvaluationRequest,
    AgentLabExportRequest,
    AgentLabFailureRegressionRequest,
    AgentLabFeedbackRequest,
    AgentLabLunaConsumerReviewRequest,
    AgentLabMessageRequest,
    AgentLabMockWebhookRequest,
    AgentLabRegressionRequest,
    AgentLabReleaseRequest,
    AgentLabSessionRequest,
    ApprovalResponse,
    EventRequest,
    FriendRequestCreate,
    MessageRequest,
    PersonCreateRequest,
    ShareClaimRequest,
    ShareCreateRequest,
    TripCopyRequest,
    TripJoinRequest,
    TripPersonRequest,
    VaycaLabReplanningBatchRequest,
    VaycaLabReplanningRunRequest,
    WhatsAppLinkRequest,
)
from vayca_agent.api.throttle import RequestThrottle
from vayca_agent.channels.loopmessage import (
    LoopMessageWebhookAuthError,
    normalize_loopmessage_inbound,
    require_loopmessage_webhook_auth,
)
from vayca_agent.channels.registry import build_channel_registry
from vayca_agent.channels.resend import (
    ResendWebhookVerificationError,
    normalize_resend_inbound,
    resend_delivery_id,
)
from vayca_agent.channels.whatsapp import WhatsAppWebhookAuthError
from vayca_agent.db.checkpoints import checkpoint_saver
from vayca_agent.db.repositories import (
    ApprovalAlreadyResolvedError,
    NotFoundError,
    TenantScopeError,
)
from vayca_agent.db.session import UnitOfWork, create_engine, create_session_factory
from vayca_agent.domain.events import ExternalEvent
from vayca_agent.domain.messages import IncomingEnvelope
from vayca_agent.logging import configure_logging, get_logger, log_request
from vayca_agent.providers.errors import ProviderError
from vayca_agent.services.admin_costs import build_cost_report, build_run_trace


class RuntimeUnavailable(RuntimeError):
    """Raised when a deployment has not supplied its application runtime."""


def _marketing_directory() -> Path:
    bundled = Path(__file__).resolve().parents[2] / "marketing"
    if bundled.is_dir():
        return bundled
    return Path(__file__).resolve().parents[4] / "marketing"


MARKETING_DIRECTORY = _marketing_directory()
MARKETING_HEADERS = {
    "Cache-Control": "public, max-age=300",
    "Content-Security-Policy": "default-src 'self'; img-src 'self' data:; style-src 'self'; "
    "script-src 'self'; connect-src 'none'; base-uri 'none'; frame-ancestors 'none'",
    "Referrer-Policy": "strict-origin-when-cross-origin",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
}
ADMIN_DIRECTORY = Path(__file__).resolve().parent / "static" / "admin"
LAB_DIRECTORY = Path(__file__).resolve().parent / "static" / "lab"
LAB_RUNTIME_DIRECTORY = Path(__file__).resolve().parents[2] / "var" / "lab" / "runs" / "ui"
ADMIN_HEADERS = {
    "Cache-Control": "no-store",
    "Content-Security-Policy": "default-src 'self'; style-src 'self'; script-src 'self'; "
    "connect-src 'self'; base-uri 'none'; frame-ancestors 'none'",
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
}
LAB_HEADERS = {
    **ADMIN_HEADERS,
    "Content-Security-Policy": "default-src 'self'; style-src 'self'; script-src 'self'; "
    "connect-src 'self'; base-uri 'none'; frame-ancestors 'none'",
}


class _UnavailableCoordinator:
    """Keep health/OpenAPI available while the optional runtime is absent."""

    def __init__(self, reason: str) -> None:
        self.reason = reason

    def _raise(self) -> NoReturn:
        raise RuntimeUnavailable(self.reason)

    async def process_message(
        self, envelope: IncomingEnvelope, *, thread_id: str
    ) -> Mapping[str, object]:
        del envelope, thread_id
        self._raise()

    async def process_event(self, event: ExternalEvent, *, thread_id: str) -> Mapping[str, object]:
        del event, thread_id
        self._raise()

    async def get_trip(
        self, tenant_id: UUID, user_id: UUID, trip_id: UUID
    ) -> Mapping[str, object] | None:
        del tenant_id, user_id, trip_id
        self._raise()

    async def get_weather(
        self, location: str, *, date: date | str | None = None, days: int = 1
    ) -> NoReturn:
        del location, date, days
        self._raise()

    async def get_flight_status(
        self, airline_code: str, flight_number: str, departure_date: date | str
    ) -> NoReturn:
        del airline_code, flight_number, departure_date
        self._raise()

    async def resume_approval(
        self,
        tenant_id: UUID,
        user_id: UUID,
        approval_id: UUID,
        resume: Command,
    ) -> Mapping[str, object]:
        del tenant_id, user_id, approval_id, resume
        self._raise()

    async def process_webhook(
        self,
        *,
        provider: str,
        webhook_id: str,
        payload: Mapping[str, object],
        envelope: IncomingEnvelope,
        thread_id: str,
    ) -> Mapping[str, object]:
        del provider, webhook_id, payload, envelope, thread_id
        self._raise()


def _secret_value(value: object) -> str | None:
    if value is None:
        return None
    getter = getattr(value, "get_secret_value", None)
    result = getter() if getter is not None else value
    return str(result) if result else None


def _settings_env(settings: Any) -> str:
    return str(getattr(settings, "app_env", "")).lower()


def _request_id(request: Request) -> str:
    if getattr(request.state, "request_id", None):
        return request.state.request_id
    value = request.headers.get("x-request-id", "").strip()
    try:
        request.state.request_id = str(UUID(value))
    except ValueError:
        request.state.request_id = str(uuid4())
    return request.state.request_id


def _header(request: Request, *names: str) -> str | None:
    for name in names:
        value = request.headers.get(name)
        if value and value.strip():
            return value.strip()
    return None


def _scope(request: Request, settings: Any, *, require_user: bool = True) -> RequestScope:
    if _settings_env(settings) not in {"development", "test"}:
        assertion_secret = _secret_value(getattr(settings, "internal_principal_secret", None))
        if not assertion_secret or not assertion_secret.strip():
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="private principal authentication is not configured",
            )
        assertion = _header(request, "x-vayca-principal")
        if not assertion:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="authenticated principal assertion is required",
            )
        try:
            principal = verify_principal_assertion(assertion, secret=assertion_secret)
        except PrincipalAssertionError as exc:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="invalid authenticated principal assertion",
            ) from exc
        return RequestScope(
            tenant_id=principal.tenant_id,
            user_id=principal.user_id,
            request_id=_request_id(request),
        )
    tenant_value = _header(
        request,
        "x-tenant-id",
        "x-authenticated-tenant-id",
        "x-user-tenant-id",
    )
    user_value = _header(
        request,
        "x-user-id",
        "x-authenticated-user-id",
        "x-user-user-id",
    )
    if _settings_env(settings) in {"development", "test"}:
        tenant_value = tenant_value or str(DEVELOPMENT_TENANT_ID)
        user_value = user_value or str(DEVELOPMENT_USER_ID)
    if not tenant_value or (require_user and not user_value):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="authenticated tenant and user context is required",
        )
    try:
        tenant_id = UUID(tenant_value)
        user_id = UUID(user_value or str(DEVELOPMENT_USER_ID))
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="tenant and user context must be UUIDs",
        ) from exc
    return RequestScope(tenant_id=tenant_id, user_id=user_id, request_id=_request_id(request))


def _require_internal_key(request: Request, settings: Any) -> None:
    expected = _secret_value(getattr(settings, "internal_api_key", None))
    if expected is None or not expected.strip():
        if _settings_env(settings) in {"development", "test"}:
            return
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="private API authentication is not configured",
        )
    supplied = request.headers.get("x-internal-api-key")
    if not supplied or not secrets.compare_digest(supplied, expected):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="invalid internal API key",
            headers={"WWW-Authenticate": "X-Internal-API-Key"},
        )


def _require_admin(request: Request, settings: Any) -> None:
    username = str(getattr(settings, "admin_username", "") or "")
    password = _secret_value(getattr(settings, "admin_password", None)) or ""
    if not username or not password:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not Found")

    authorization = request.headers.get("authorization", "")
    scheme, _, encoded = authorization.partition(" ")
    supplied_user = supplied_password = ""
    if scheme.lower() == "basic" and encoded:
        try:
            decoded = base64.b64decode(encoded, validate=True).decode("utf-8")
            supplied_user, separator, supplied_password = decoded.partition(":")
            if not separator:
                supplied_user = supplied_password = ""
        except (ValueError, UnicodeDecodeError):
            supplied_user = supplied_password = ""
    valid_user = secrets.compare_digest(supplied_user, username)
    valid_password = secrets.compare_digest(supplied_password, password)
    if not (valid_user and valid_password):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="admin credentials required",
            headers={"WWW-Authenticate": 'Basic realm="VAYCA admin"'},
        )


async def _authorize(
    request: Request, container: AppContainer, *, require_user: bool = True
) -> RequestScope:
    _require_internal_key(request, container.settings)
    return _scope(request, container.settings, require_user=require_user)


def _thread_id(*values: object) -> str:
    for value in values:
        if value is None:
            continue
        text = str(value).strip()
        if text:
            return text[:300]
    return str(uuid4())


def _message_envelope(body: MessageRequest, scope: RequestScope) -> IncomingEnvelope:
    metadata = dict(body.metadata)
    metadata["request_id"] = scope.request_id
    if body.conversation_id is not None:
        metadata["conversation_id"] = str(body.conversation_id)
    if body.trip_id is not None:
        metadata["trip_id"] = str(body.trip_id)
    if body.thread_id:
        metadata["thread_id"] = body.thread_id
    if body.payload:
        metadata["payload"] = body.payload
    return IncomingEnvelope(
        tenant_id=scope.tenant_id,
        user_id=scope.user_id,
        channel=body.channel,
        provider=body.provider,
        external_message_id=body.external_message_id,
        external_thread_id=body.external_thread_id,
        sender=body.sender,
        recipients=body.recipients,
        text=body.text,
        attachments=body.attachments,
        timestamp=body.timestamp,
        metadata=metadata,
    )


def _whatsapp_scope(request: Request, settings: Any) -> RequestScope:
    tenant_id = getattr(settings, "whatsapp_tenant_id", None)
    user_id = getattr(settings, "whatsapp_user_id", None)
    if tenant_id is not None and user_id is not None:
        return RequestScope(
            tenant_id=tenant_id,
            user_id=user_id,
            request_id=_request_id(request),
        )
    return _scope(request, settings)


def _external_event(body: EventRequest, scope: RequestScope) -> ExternalEvent:
    return ExternalEvent(
        tenant_id=scope.tenant_id,
        user_id=scope.user_id,
        trip_id=body.trip_id,
        event_type=body.event_type,
        source_provider=body.source_provider,
        external_event_id=body.external_event_id,
        payload=body.payload,
        occurred_at=body.occurred_at,
    )


async def _read_json(request: Request) -> Mapping[str, object]:
    try:
        value = await request.json()
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="invalid JSON body"
        ) from exc
    if not isinstance(value, Mapping):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="JSON body must be an object"
        )
    return value


async def _maybe_await(value: Any) -> Any:
    return await value if inspect.isawaitable(value) else value


async def _call(container: AppContainer, method_name: str, *args: Any, **kwargs: Any) -> Any:
    try:
        method = getattr(container.coordinator, method_name, None)
        if method is None:
            raise RuntimeUnavailable(f"coordinator does not implement {method_name}")
        return await _maybe_await(method(*args, **kwargs))
    except RuntimeUnavailable as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)
        ) from exc
    except (NotFoundError, TenantScopeError) as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="record not found"
        ) from exc
    except ApprovalAlreadyResolvedError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except ProviderError as exc:
        if exc.code in {"INVALID_LOCATION", "INVALID_FLIGHT", "DATE_OUTSIDE_SUPPORTED_RANGE"}:
            code = status.HTTP_422_UNPROCESSABLE_ENTITY
        elif exc.code == "FLIGHT_NOT_FOUND":
            code = status.HTTP_404_NOT_FOUND
        else:
            code = status.HTTP_502_BAD_GATEWAY
        raise HTTPException(status_code=code, detail=exc.as_dict()) from exc
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)
        ) from exc


def _jsonable(value: Any) -> Any:
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, (UUID, datetime, date)):
        return str(value)
    if isinstance(value, Enum):
        return value.value
    if hasattr(value, "model_dump"):
        return _jsonable(value.model_dump(mode="python"))
    if isinstance(value, Mapping):
        return {str(key): _jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_jsonable(item) for item in value]
    return str(value)


def _replanning_scenario_view(scenario: Any) -> dict[str, Any]:
    """Return the visible fixture without evaluator-only expectations."""

    return _jsonable(
        {
            "schema": scenario.schema,
            "case_id": scenario.case_id,
            "family_id": scenario.family_id,
            "fixture_reference": scenario.fixture_reference,
            "source": scenario.source,
            "scenario_version": scenario.scenario_version,
            "actor_id": scenario.actor_id,
            "generator": scenario.generator,
            "task": scenario.task,
            "trip": scenario.trip,
            "disruption": scenario.disruption,
        }
    )


def _replanning_artifact(path: Path) -> Any:
    if path.suffix == ".json":
        return json.loads(path.read_text(encoding="utf-8"))
    if path.suffix == ".jsonl":
        return [
            json.loads(line)
            for line in path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
    return path.read_text(encoding="utf-8")


def _replanning_run_view(result: Any, scenario: Any) -> dict[str, Any]:
    artifact_paths = {
        name: result.output_dir / filename for name, filename in result.record.artifacts.items()
    }
    return _jsonable(
        {
            "scenario": _replanning_scenario_view(scenario),
            "run": result.record,
            "proposal": _replanning_artifact(artifact_paths["proposal"]),
            "evaluation": _replanning_artifact(artifact_paths["evaluation"]),
            "trace": _replanning_artifact(artifact_paths["trace"]),
            "report": _replanning_artifact(artifact_paths["report"]),
            "artifact_names": sorted(path.name for path in artifact_paths.values()),
            "artifact_directory": str(result.output_dir),
        }
    )


def _response(value: Any) -> Any:
    if value is None:
        return {"accepted": True}
    if isinstance(value, Mapping):
        return _jsonable(value)
    return {"result": _jsonable(value)}


def _runtime_factory() -> Callable[..., Any] | None:
    try:
        module = importlib.import_module("vayca_agent.services.runtime")
    except ModuleNotFoundError as exc:
        if exc.name in {"vayca_agent.services", "vayca_agent.services.runtime"}:
            return None
        raise
    factory = getattr(module, "create_runtime", None) or getattr(module, "build_runtime", None)
    if factory is None:
        return None
    return factory


async def _default_container(settings: Any) -> AppContainer:
    from vayca_agent.config import validate_runtime_settings

    validate_runtime_settings(
        settings,
        private_api=True,
        lab_only=bool(getattr(settings, "agent_lab_only", False)),
    )
    factory = _runtime_factory()
    if factory is None:
        return AppContainer(
            settings=settings,
            coordinator=_UnavailableCoordinator(
                "application runtime is not installed; provide services.runtime.create_runtime"
            ),
            loopmessage_verifier=lambda headers: require_loopmessage_webhook_auth(
                headers, getattr(settings, "loopmessage_webhook_token", None)
            ),
        )

    engine = create_engine(getattr(settings, "database_url", None))
    session_factory = create_session_factory(engine)

    def unit_of_work_factory() -> UnitOfWork:
        return UnitOfWork(session_factory)

    channels = build_channel_registry(settings)
    checkpoint_context = checkpoint_saver(getattr(settings, "database_url", None))
    try:
        checkpointer = await checkpoint_context.__aenter__()
        setup = getattr(checkpointer, "setup", None)
        if setup is not None and getattr(settings, "checkpoint_auto_setup", True):
            await _maybe_await(setup())
        runtime = factory(
            settings=settings,
            session_factory=session_factory,
            unit_of_work_factory=unit_of_work_factory,
            checkpointer=checkpointer,
            channel_registry=channels,
        )
        runtime = await _maybe_await(runtime)
    except BaseException:
        await checkpoint_context.__aexit__(None, None, None)
        await engine.dispose()
        raise

    resend_adapter = channels.get("resend")
    resend_verifier = getattr(resend_adapter, "verify_webhook", None)
    return AppContainer(
        settings=settings,
        coordinator=runtime,
        session_factory=session_factory,
        checkpointer=checkpointer,
        channel_registry=channels,
        loopmessage_verifier=lambda headers: require_loopmessage_webhook_auth(
            headers, getattr(settings, "loopmessage_webhook_token", None)
        ),
        resend_verifier=resend_verifier,
        checkpoint_context=checkpoint_context,
        engine=engine,
        owns_resources=True,
    )


def create_app(
    *,
    settings: Any | None = None,
    coordinator: ApplicationCoordinator | None = None,
    container: AppContainer | None = None,
    checkpointer: Any | None = None,
    session_factory: Any | None = None,
    saver: Any | None = None,
    loopmessage_verifier: Callable[[Mapping[str, str]], Any] | None = None,
    resend_verifier: Callable[[bytes, Mapping[str, str]], Any] | None = None,
) -> FastAPI:
    """Create the HTTP application with injectable runtime seams for tests."""

    if settings is None:
        from vayca_agent.config import get_settings

        settings = get_settings()
    injected = container
    if injected is None and coordinator is not None:
        injected = AppContainer(
            settings=settings,
            coordinator=coordinator,
            checkpointer=checkpointer if checkpointer is not None else saver,
            session_factory=session_factory,
            loopmessage_verifier=loopmessage_verifier,
            resend_verifier=resend_verifier,
        )

    logger = get_logger(getattr(settings, "app_name", "vayca-agent"))

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        configure_logging(str(getattr(settings, "log_level", "INFO")))
        embedded = getattr(settings, "embedded_inbox_worker", False)
        if embedded and not getattr(settings, "whatsapp_tenant_id", None):
            raise ValueError("WHATSAPP_TENANT_ID is required for the embedded worker")
        owns_container = injected is None
        active = injected or await _default_container(settings)
        app.state.container = active
        log_request(
            logger, "agent_runtime_started", environment=getattr(settings, "app_env", "development")
        )
        worker = None
        if embedded:
            from vayca_agent.services.worker import poll

            worker = asyncio.create_task(poll(active, settings.whatsapp_tenant_id))
        app.state.inbox_worker = worker
        try:
            yield
        finally:
            try:
                if worker is not None:
                    worker.cancel()
                    with suppress(asyncio.CancelledError):
                        await worker
            finally:
                if owns_container:
                    await active.aclose()
                log_request(logger, "agent_runtime_stopped")

    app = FastAPI(
        title=str(getattr(settings, "app_name", "vayca-agent")),
        version="0.1.0",
        lifespan=lifespan,
    )
    app.state.settings = settings
    # ponytail: process-local gate; Cloud Run max=1 keeps this global for the MVP,
    # move the limit to the edge or a shared store when the service scales out.
    app.state.request_throttle = RequestThrottle(
        int(getattr(settings, "request_max_in_flight", 20))
    )
    if injected is not None:
        app.state.container = injected
    app.mount(
        "/assets",
        StaticFiles(directory=MARKETING_DIRECTORY / "assets"),
        name="marketing-assets",
    )

    from vayca_agent.services.social import ShareConflict, ShareUnavailable

    @app.exception_handler(ShareUnavailable)
    async def unavailable_share(_request: Request, _exc: ShareUnavailable) -> JSONResponse:
        return JSONResponse({"detail": "invitation unavailable"}, status_code=404)

    @app.exception_handler(ShareConflict)
    async def conflicting_share(_request: Request, exc: ShareConflict) -> JSONResponse:
        return JSONResponse({"detail": str(exc)}, status_code=409)

    @app.exception_handler(TenantScopeError)
    async def unavailable_tenant_record(_request: Request, _exc: TenantScopeError) -> JSONResponse:
        return JSONResponse({"detail": "record not found"}, status_code=404)

    @app.middleware("http")
    async def request_log(request: Request, call_next):
        request_id = _request_id(request)
        started = time.perf_counter()
        status_code = 500
        acquired = False
        try:
            if getattr(settings, "public_channel_only", False):
                from vayca_agent.api.public_routes import allowed

                if not allowed(request.method, request.url.path):
                    status_code = 404
                    response = JSONResponse({"detail": "Not Found"}, status_code=404)
                    response.headers["x-request-id"] = request_id
                    return response
            if request.url.path != "/health":
                acquired = await app.state.request_throttle.try_acquire()
                if not acquired:
                    status_code = 429
                    response = JSONResponse(
                        {"detail": "Too many requests; try again shortly."},
                        status_code=429,
                        headers={"Cache-Control": "no-store", "Retry-After": "1"},
                    )
                    response.headers["x-request-id"] = request_id
                    return response
            response = await call_next(request)
            status_code = response.status_code
            response.headers["x-request-id"] = request_id
            return response
        finally:
            if acquired:
                await app.state.request_throttle.release()
            log_request(
                logger,
                "http_request",
                request_id=request_id,
                route=getattr(request.scope.get("route"), "name", "unmatched"),
                status_code=status_code,
                latency_ms=round((time.perf_counter() - started) * 1000),
            )

    from vayca_agent.api.lab_center import install_lab_center

    install_lab_center(app, settings)

    @app.get("/health", tags=["system"])
    async def health() -> Mapping[str, str]:
        worker = getattr(app.state, "inbox_worker", None)
        if worker is not None and worker.done():
            raise HTTPException(status_code=503, detail="message worker stopped")
        return {
            "status": "ok",
            "service": str(getattr(settings, "app_name", "vayca-agent")),
            "environment": _settings_env(settings),
        }

    @app.get("/", include_in_schema=False)
    async def marketing_home() -> FileResponse:
        return FileResponse(MARKETING_DIRECTORY / "index.html", headers=MARKETING_HEADERS)

    @app.get("/styles.css", include_in_schema=False)
    async def marketing_styles() -> FileResponse:
        return FileResponse(MARKETING_DIRECTORY / "styles.css", headers=MARKETING_HEADERS)

    @app.get("/script.js", include_in_schema=False)
    async def marketing_script() -> FileResponse:
        return FileResponse(MARKETING_DIRECTORY / "script.js", headers=MARKETING_HEADERS)

    @app.get("/admin", include_in_schema=False)
    async def admin_home(request: Request) -> FileResponse:
        _require_admin(request, settings)
        return FileResponse(ADMIN_DIRECTORY / "index.html", headers=ADMIN_HEADERS)

    @app.get("/admin/assets/style.css", include_in_schema=False)
    async def admin_styles(request: Request) -> FileResponse:
        _require_admin(request, settings)
        return FileResponse(ADMIN_DIRECTORY / "style.css", headers=ADMIN_HEADERS)

    @app.get("/admin/assets/app.js", include_in_schema=False)
    async def admin_script(request: Request) -> FileResponse:
        _require_admin(request, settings)
        return FileResponse(ADMIN_DIRECTORY / "app.js", headers=ADMIN_HEADERS)

    def _require_agent_lab(request: Request) -> None:
        if getattr(settings, "agent_lab_accounts_enabled", False):
            if getattr(request.state, "lab_member", None) is None:
                raise HTTPException(status_code=401, detail="Sign in to VAYCA Lab")
        else:
            _require_admin(request, settings)
        if not getattr(settings, "agent_lab_enabled", False):
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not Found")

    def _lab_service(request: Request, active: AppContainer):
        _require_agent_lab(request)
        from vayca_agent.services.agent_lab import AgentLab
        from vayca_agent.services.cloud_run_jobs import CloudRunJobLauncher

        persistence = getattr(active.coordinator, "coordinator", active.coordinator)
        if not callable(getattr(persistence, "_unit_of_work", None)):
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="agent lab requires a persistence-backed runtime",
            )
        return AgentLab(
            active.coordinator,
            worker_launcher=CloudRunJobLauncher.from_settings(active.settings),
            daily_model_budget_usd=getattr(
                active.settings, "agent_lab_daily_model_budget_usd", None
            ),
        )

    def _lab_budget_errors() -> tuple[type[BaseException], ...]:
        from vayca_agent.services import agent_lab, evaluation_budget
        from vayca_agent.services.evaluation_budget import EvaluationBudgetExceeded

        return tuple(
            error
            for error in (
                getattr(agent_lab, "BudgetExceeded", None),
                getattr(agent_lab, "AgentLabBudgetExceeded", None),
                getattr(evaluation_budget, "BudgetExceeded", None),
                EvaluationBudgetExceeded,
            )
            if isinstance(error, type)
        )

    @app.get("/admin/lab", include_in_schema=False)
    async def agent_lab_home(request: Request) -> FileResponse:
        _require_agent_lab(request)
        return FileResponse(LAB_DIRECTORY / "index.html", headers=LAB_HEADERS)

    @app.get("/admin/lab/assets/style.css", include_in_schema=False)
    async def agent_lab_styles(request: Request) -> FileResponse:
        _require_agent_lab(request)
        return FileResponse(LAB_DIRECTORY / "style.css", headers=LAB_HEADERS)

    @app.get("/admin/lab/assets/app.js", include_in_schema=False)
    async def agent_lab_script(request: Request) -> FileResponse:
        _require_agent_lab(request)
        return FileResponse(LAB_DIRECTORY / "app.js", headers=LAB_HEADERS)

    @app.get("/admin/lab/replanning", include_in_schema=False)
    async def agent_lab_replanning_home(request: Request) -> FileResponse:
        _require_agent_lab(request)
        return FileResponse(LAB_DIRECTORY / "replanning.html", headers=LAB_HEADERS)

    @app.get("/admin/lab/assets/replanning.css", include_in_schema=False)
    async def agent_lab_replanning_styles(request: Request) -> FileResponse:
        _require_agent_lab(request)
        return FileResponse(LAB_DIRECTORY / "replanning.css", headers=LAB_HEADERS)

    @app.get("/admin/lab/assets/replanning.js", include_in_schema=False)
    async def agent_lab_replanning_script(request: Request) -> FileResponse:
        _require_agent_lab(request)
        return FileResponse(LAB_DIRECTORY / "replanning.js", headers=LAB_HEADERS)

    @app.get("/v1/admin/lab/replanning/scenarios", include_in_schema=False)
    async def agent_lab_replanning_scenarios(
        request: Request,
        seed: int = Query(default=7),
        count: int = Query(default=3, ge=1, le=10),
    ) -> JSONResponse:
        _require_agent_lab(request)
        from vayca_agent.lab.models import GeneratedCaseConfig
        from vayca_agent.lab.scenario import generate_cases, load_reference_bundle

        try:
            config = GeneratedCaseConfig(seed=seed, count=count)
            generated = generate_cases(config)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return JSONResponse(
            content={
                "reference": _replanning_scenario_view(load_reference_bundle().scenario),
                "generated": [_replanning_scenario_view(bundle.scenario) for bundle in generated],
                "generator": _jsonable(config),
            },
            headers={"Cache-Control": "no-store"},
        )

    @app.post("/v1/admin/lab/replanning/run", include_in_schema=False)
    async def agent_lab_replanning_run(
        body: VaycaLabReplanningRunRequest,
        request: Request,
    ) -> JSONResponse:
        _require_agent_lab(request)
        if body.mode == "real" and (not body.confirm_real or not body.model):
            raise HTTPException(
                status_code=400,
                detail="real mode requires an explicit model and confirm_real=true",
            )
        from vayca_agent.lab.runner import run_case
        from vayca_agent.lab.scenario import load_reference_bundle

        if body.case_id != "delayed_arrival_001":
            raise HTTPException(status_code=404, detail="only the reference case is available here")
        bundle = load_reference_bundle()
        output_dir = LAB_RUNTIME_DIRECTORY / uuid4().hex
        result = await run_case(
            bundle.scenario,
            expectations=bundle.expectations,
            mode=body.mode,
            model=body.model if body.mode == "real" else None,
            output_dir=output_dir,
            wall_clock_seconds=60.0,
            max_tool_calls=20,
        )
        return JSONResponse(
            content=_replanning_run_view(result, bundle.scenario),
            status_code=status.HTTP_201_CREATED,
            headers={"Cache-Control": "no-store"},
        )

    @app.post("/v1/admin/lab/replanning/batch", include_in_schema=False)
    async def agent_lab_replanning_batch(
        body: VaycaLabReplanningBatchRequest,
        request: Request,
    ) -> JSONResponse:
        _require_agent_lab(request)
        if body.mode == "real" and (not body.confirm_real or not body.model):
            raise HTTPException(
                status_code=400,
                detail="real mode requires an explicit model and confirm_real=true",
            )
        from vayca_agent.lab.models import GeneratedCaseConfig
        from vayca_agent.lab.runner import run_batch
        from vayca_agent.lab.scenario import generate_cases

        try:
            config = GeneratedCaseConfig(
                seed=body.seed,
                count=body.count,
                arrival_delay_minutes=tuple(body.arrival_delay_minutes),
                transfer_minutes=tuple(body.transfer_minutes),
                required_buffer_minutes=tuple(body.required_buffer_minutes),
                alternative_available=body.alternative_available,
            )
            bundles = generate_cases(config)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        output_dir = LAB_RUNTIME_DIRECTORY / "batches" / uuid4().hex
        result = await run_batch(
            config,
            mode=body.mode,
            model=body.model if body.mode == "real" else None,
            output_dir=output_dir,
            wall_clock_seconds=60.0,
        )
        return JSONResponse(
            content={
                "generator": _jsonable(config),
                "summary": _jsonable(result.summary),
                "report": (output_dir / "report.md").read_text(encoding="utf-8"),
                "cases": [
                    _replanning_run_view(run, bundle.scenario)
                    for bundle, run in zip(bundles, result.runs, strict=True)
                ],
                "artifact_directory": str(output_dir),
            },
            status_code=status.HTTP_201_CREATED,
            headers={"Cache-Control": "no-store"},
        )

    @app.get(
        "/v1/admin/lab/replanning/artifacts/{run_id}/{artifact_name}",
        include_in_schema=False,
    )
    async def agent_lab_replanning_artifact(
        run_id: str,
        artifact_name: str,
        request: Request,
    ) -> FileResponse:
        _require_agent_lab(request)
        allowed_artifacts = {
            "run.json",
            "trace.jsonl",
            "proposal.json",
            "evaluation.json",
            "report.md",
        }
        if artifact_name not in allowed_artifacts or not LAB_RUNTIME_DIRECTORY.is_dir():
            raise HTTPException(status_code=404, detail="lab artifact not found")
        for run_file in LAB_RUNTIME_DIRECTORY.rglob("run.json"):
            try:
                record = json.loads(run_file.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if str(record.get("run_id")) != run_id:
                continue
            target = run_file.parent / artifact_name
            if target.is_file():
                return FileResponse(target, headers=LAB_HEADERS)
        raise HTTPException(status_code=404, detail="lab artifact not found")

    @app.post("/v1/admin/lab/sessions", include_in_schema=False)
    async def agent_lab_create_session(
        body: AgentLabSessionRequest,
        request: Request,
        active: AppContainer = Depends(get_container),
    ) -> JSONResponse:
        lab = _lab_service(request, active)
        try:
            result = await lab.create_session(body.mode)
        except ValueError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        return JSONResponse(content=result, status_code=status.HTTP_201_CREATED)

    @app.post("/v1/admin/lab/mock-webhook", include_in_schema=False)
    async def agent_lab_mock_webhook(
        body: AgentLabMockWebhookRequest,
        request: Request,
        active: AppContainer = Depends(get_container),
    ) -> JSONResponse:
        lab = _lab_service(request, active)
        from vayca_agent.services.agent_lab import LAB_TENANT_ID
        from vayca_agent.services.inbox import process

        session_id = body.session_id
        try:
            session = None
            if session_id is None:
                session = await lab.create_session(
                    "mock", transport="mock-webhook", mock_sender=body.sender
                )
                session_id = UUID(session["session_id"])
            message = await lab.send_mock_webhook(
                session_id,
                sender=body.sender,
                text=body.text,
                message_id=body.message_id,
                timestamp=body.timestamp,
            )
            processing = await process(
                active.coordinator,
                LAB_TENANT_ID,
                UUID(message["work_id"]),
                evaluation_inline=True,
            )
            view = await lab.view(session_id)
        except (NotFoundError, TenantScopeError) as exc:
            raise HTTPException(status_code=404, detail="agent lab session not found") from exc
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return JSONResponse(
            content=_jsonable(
                {
                    "session": session,
                    "session_id": str(session_id),
                    "message": message,
                    "processing": processing,
                    "view": view,
                    "consumer_review": view["consumer_review"],
                }
            ),
            status_code=status.HTTP_202_ACCEPTED,
            headers={"Cache-Control": "no-store"},
        )

    @app.get("/v1/admin/lab/sessions/{session_id}", include_in_schema=False)
    async def agent_lab_view_session(
        session_id: UUID,
        request: Request,
        active: AppContainer = Depends(get_container),
    ) -> JSONResponse:
        lab = _lab_service(request, active)
        try:
            result = await lab.view(session_id)
        except (NotFoundError, TenantScopeError) as exc:
            raise HTTPException(status_code=404, detail="agent lab session not found") from exc
        return JSONResponse(content=_jsonable(result), headers={"Cache-Control": "no-store"})

    @app.get("/v1/admin/lab/sessions/{session_id}/consumer-review", include_in_schema=False)
    async def agent_lab_consumer_review(
        session_id: UUID,
        request: Request,
        active: AppContainer = Depends(get_container),
    ) -> JSONResponse:
        lab = _lab_service(request, active)
        try:
            view = await lab.view(session_id)
        except (NotFoundError, TenantScopeError) as exc:
            raise HTTPException(status_code=404, detail="agent lab session not found") from exc
        return JSONResponse(
            content=_jsonable(
                {"session_id": str(session_id), "consumer_review": view["consumer_review"]}
            ),
            headers={"Cache-Control": "no-store"},
        )

    @app.post("/v1/admin/lab/sessions/{session_id}/consumer-review/luna", include_in_schema=False)
    async def agent_lab_luna_consumer_review(
        session_id: UUID,
        body: AgentLabLunaConsumerReviewRequest,
        request: Request,
        active: AppContainer = Depends(get_container),
    ) -> JSONResponse:
        lab = _lab_service(request, active)
        try:
            result = await lab.record_luna_consumer_review(session_id, body.model_dump(mode="json"))
        except (NotFoundError, TenantScopeError) as exc:
            raise HTTPException(status_code=404, detail="agent lab session not found") from exc
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return JSONResponse(
            content=_jsonable(result),
            status_code=(
                status.HTTP_201_CREATED
                if result.get("status") == "recorded"
                else status.HTTP_200_OK
            ),
            headers={"Cache-Control": "no-store"},
        )

    @app.post("/v1/admin/lab/sessions/{session_id}/reset", include_in_schema=False)
    async def agent_lab_reset_session(
        session_id: UUID,
        request: Request,
        active: AppContainer = Depends(get_container),
    ) -> JSONResponse:
        lab = _lab_service(request, active)
        try:
            result = await lab.reset_session(session_id)
        except (NotFoundError, TenantScopeError) as exc:
            raise HTTPException(status_code=404, detail="agent lab session not found") from exc
        except ValueError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        return JSONResponse(content=result, status_code=status.HTTP_201_CREATED)

    @app.post("/v1/admin/lab/sessions/{session_id}/messages", include_in_schema=False)
    async def agent_lab_message(
        session_id: UUID,
        body: AgentLabMessageRequest,
        request: Request,
        active: AppContainer = Depends(get_container),
    ) -> JSONResponse:
        lab = _lab_service(request, active)
        budget_errors = _lab_budget_errors()

        try:
            result = await lab.send_message(session_id, body.text)
        except (NotFoundError, TenantScopeError) as exc:
            raise HTTPException(status_code=404, detail="agent lab session not found") from exc
        except budget_errors as exc:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail=str(exc),
                headers={"Retry-After": "3600"},
            ) from exc
        except ValueError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        location = str(result.get("status_url") or "")
        return JSONResponse(
            content=_jsonable(result),
            status_code=status.HTTP_202_ACCEPTED,
            headers={"Location": location} if location else None,
        )

    @app.post("/v1/admin/lab/jobs/{work_id}/trigger", include_in_schema=False)
    async def agent_lab_trigger(
        work_id: UUID,
        request: Request,
        session_id: UUID = Query(...),
        active: AppContainer = Depends(get_container),
    ) -> JSONResponse:
        lab = _lab_service(request, active)
        try:
            result = await lab.trigger_worker(session_id, work_id)
        except (NotFoundError, TenantScopeError) as exc:
            raise HTTPException(status_code=404, detail="agent lab job not found") from exc
        return JSONResponse(content=_jsonable(result), status_code=status.HTTP_202_ACCEPTED)

    @app.get("/v1/admin/lab/jobs/{work_id}", include_in_schema=False)
    async def agent_lab_job(
        work_id: UUID,
        request: Request,
        session_id: UUID = Query(...),
        active: AppContainer = Depends(get_container),
    ) -> JSONResponse:
        lab = _lab_service(request, active)
        try:
            result = await lab.job(session_id, work_id)
        except (NotFoundError, TenantScopeError) as exc:
            raise HTTPException(status_code=404, detail="agent lab job not found") from exc
        return JSONResponse(content=_jsonable(result), headers={"Cache-Control": "no-store"})

    @app.post(
        "/v1/admin/lab/sessions/{session_id}/approvals/{approval_id}",
        include_in_schema=False,
    )
    async def agent_lab_approval(
        session_id: UUID,
        approval_id: UUID,
        body: AgentLabApprovalRequest,
        request: Request,
        active: AppContainer = Depends(get_container),
    ) -> JSONResponse:
        lab = _lab_service(request, active)
        try:
            result = await lab.approve(
                session_id,
                approval_id,
                approved=body.approved,
                response=body.response,
            )
        except (NotFoundError, TenantScopeError) as exc:
            raise HTTPException(status_code=404, detail="agent lab approval not found") from exc
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return JSONResponse(content=_jsonable(result), status_code=status.HTTP_202_ACCEPTED)

    @app.post("/v1/admin/lab/sessions/{session_id}/feedback", include_in_schema=False)
    async def agent_lab_feedback(
        session_id: UUID,
        body: AgentLabFeedbackRequest,
        request: Request,
        active: AppContainer = Depends(get_container),
    ) -> JSONResponse:
        lab = _lab_service(request, active)
        try:
            result = await lab.feedback(
                session_id,
                run_id=body.run_id,
                helpful=body.helpful,
                correction=body.correction,
            )
        except (NotFoundError, TenantScopeError) as exc:
            raise HTTPException(status_code=404, detail="agent lab run not found") from exc
        return JSONResponse(content=_jsonable(result), status_code=status.HTTP_201_CREATED)

    @app.post("/v1/admin/lab/sessions/{session_id}/export", include_in_schema=False)
    async def agent_lab_export(
        session_id: UUID,
        body: AgentLabExportRequest,
        request: Request,
        active: AppContainer = Depends(get_container),
    ) -> JSONResponse:
        lab = _lab_service(request, active)
        try:
            result = await lab.export_case(
                session_id,
                expected=body.expected,
                reviewed=body.reviewed,
            )
            jsonl = await lab.export_jsonl(
                session_id,
                expected=body.expected,
                reviewed=body.reviewed,
            )
        except (NotFoundError, TenantScopeError) as exc:
            raise HTTPException(status_code=404, detail="agent lab session not found") from exc
        return JSONResponse(content={"case": result, "jsonl": jsonl})

    @app.get("/v1/admin/lab/suites", include_in_schema=False)
    async def agent_lab_suites(
        request: Request,
        active: AppContainer = Depends(get_container),
    ) -> JSONResponse:
        lab = _lab_service(request, active)
        return JSONResponse(
            content=_jsonable(await lab.list_suites()),
            headers={"Cache-Control": "no-store"},
        )

    @app.get("/v1/admin/lab/history", include_in_schema=False)
    async def agent_lab_history(
        request: Request,
        session_id: UUID = Query(...),
        offset: int = Query(0, ge=0),
        active: AppContainer = Depends(get_container),
    ) -> JSONResponse:
        lab = _lab_service(request, active)
        try:
            result = await lab.history(session_id, offset=offset)
        except (NotFoundError, TenantScopeError) as exc:
            raise HTTPException(status_code=404, detail="agent lab session not found") from exc
        return JSONResponse(content=_jsonable(result), headers={"Cache-Control": "no-store"})

    @app.get("/v1/admin/lab/failures", include_in_schema=False)
    async def agent_lab_failures(
        request: Request,
        tenant_id: UUID = Query(...),
        offset: int = Query(0, ge=0),
        limit: int = Query(50, ge=1, le=100),
        active: AppContainer = Depends(get_container),
    ) -> JSONResponse:
        lab = _lab_service(request, active)
        return JSONResponse(
            content=_jsonable(await lab.list_failures(tenant_id, offset=offset, limit=limit)),
            headers={"Cache-Control": "no-store"},
        )

    @app.get("/v1/admin/lab/failures/{failure_id}", include_in_schema=False)
    async def agent_lab_failure(
        failure_id: UUID,
        request: Request,
        tenant_id: UUID = Query(...),
        active: AppContainer = Depends(get_container),
    ) -> JSONResponse:
        lab = _lab_service(request, active)
        try:
            result = await lab.failure_detail(tenant_id, failure_id)
        except (NotFoundError, TenantScopeError) as exc:
            raise HTTPException(status_code=404, detail="agent failure not found") from exc
        return JSONResponse(content=_jsonable(result), headers={"Cache-Control": "no-store"})

    @app.post("/v1/admin/lab/failures/{failure_id}/regression", include_in_schema=False)
    async def agent_lab_failure_regression(
        failure_id: UUID,
        body: AgentLabFailureRegressionRequest,
        request: Request,
        active: AppContainer = Depends(get_container),
    ) -> JSONResponse:
        lab = _lab_service(request, active)
        try:
            result = await lab.failure_regression(
                body.tenant_id,
                failure_id,
                fixture_id=body.fixture_id,
                expected=body.expected,
                reviewed=body.reviewed,
                note=body.note,
            )
        except (NotFoundError, TenantScopeError) as exc:
            raise HTTPException(status_code=404, detail="agent failure not found") from exc
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return JSONResponse(content=_jsonable(result), status_code=status.HTTP_201_CREATED)

    @app.post("/v1/admin/lab/evaluations", include_in_schema=False)
    async def agent_lab_evaluation(
        body: AgentLabEvaluationRequest,
        request: Request,
        active: AppContainer = Depends(get_container),
    ) -> JSONResponse:
        lab = _lab_service(request, active)
        budget_errors = _lab_budget_errors()

        try:
            result = await lab.evaluate(
                suite_id=body.suite_id,
                mode=body.mode,
                case_ids=body.case_ids,
                session_id=body.session_id,
                calibration_ok=body.calibration_ok,
                execution_mode=body.execution_mode,
                judge_mode=body.judge_mode,
                purpose=body.purpose,
                calibration_id=body.calibration_id,
            )
        except (NotFoundError, TenantScopeError) as exc:
            raise HTTPException(status_code=404, detail="agent lab session not found") from exc
        except budget_errors as exc:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail=str(exc),
                headers={"Retry-After": "3600"},
            ) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return JSONResponse(content=_jsonable(result), status_code=status.HTTP_201_CREATED)

    @app.post("/v1/admin/lab/calibration", include_in_schema=False)
    async def agent_lab_calibration(
        body: AgentLabCalibrationRequest,
        request: Request,
        active: AppContainer = Depends(get_container),
    ) -> JSONResponse:
        lab = _lab_service(request, active)
        budget_errors = _lab_budget_errors()
        provider = None
        try:
            provider = lab.judge_provider()
            from vayca_agent.services import lab_evidence

            result = await lab_evidence.calibrate(
                lab,
                body.session_id,
                body.examples,
                body.dataset_version,
                provider=provider,
            )
        except (NotFoundError, TenantScopeError) as exc:
            raise HTTPException(status_code=404, detail="agent lab session not found") from exc
        except budget_errors as exc:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail=str(exc),
                headers={"Retry-After": "3600"},
            ) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        finally:
            if provider is not None:
                await provider.aclose()
        return JSONResponse(content=_jsonable(result), status_code=status.HTTP_201_CREATED)

    @app.post("/v1/admin/lab/comparison", include_in_schema=False)
    async def agent_lab_comparison(
        body: AgentLabComparisonRequest,
        request: Request,
        active: AppContainer = Depends(get_container),
    ) -> JSONResponse:
        lab = _lab_service(request, active)
        budget_errors = _lab_budget_errors()
        provider = None
        try:
            provider = lab.judge_provider()
            from vayca_agent.services import lab_evidence

            result = await lab_evidence.compare(
                lab,
                body.session_id,
                body.baseline_ids,
                body.candidate_ids,
                body.calibration_id,
                provider,
            )
        except (NotFoundError, TenantScopeError) as exc:
            raise HTTPException(status_code=404, detail="agent lab session not found") from exc
        except budget_errors as exc:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail=str(exc),
                headers={"Retry-After": "3600"},
            ) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        finally:
            if provider is not None:
                await provider.aclose()
        return JSONResponse(content=_jsonable(result), status_code=status.HTTP_201_CREATED)

    @app.post("/v1/admin/lab/regression", include_in_schema=False)
    async def agent_lab_regression(
        body: AgentLabRegressionRequest,
        request: Request,
        active: AppContainer = Depends(get_container),
    ) -> JSONResponse:
        lab = _lab_service(request, active)
        try:
            result = await lab.regression(
                body.session_id,
                body.expected,
                body.reviewed,
                body.note,
            )
        except (NotFoundError, TenantScopeError) as exc:
            raise HTTPException(status_code=404, detail="agent lab session not found") from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return JSONResponse(content=_jsonable(result), status_code=status.HTTP_201_CREATED)

    @app.get("/v1/admin/lab/evaluations/{evaluation_id}", include_in_schema=False)
    async def agent_lab_evaluation_detail(
        evaluation_id: UUID,
        request: Request,
        session_id: UUID = Query(...),
        active: AppContainer = Depends(get_container),
    ) -> JSONResponse:
        lab = _lab_service(request, active)
        try:
            result = await lab.evaluation(evaluation_id, session_id=session_id)
        except (NotFoundError, TenantScopeError) as exc:
            raise HTTPException(status_code=404, detail="agent lab evaluation not found") from exc
        return JSONResponse(content=_jsonable(result), headers={"Cache-Control": "no-store"})

    @app.post("/v1/admin/lab/cases/{case_id}/accept", include_in_schema=False)
    async def agent_lab_accept_case(
        case_id: str,
        body: AgentLabCandidateDecisionRequest,
        request: Request,
        active: AppContainer = Depends(get_container),
    ) -> JSONResponse:
        lab = _lab_service(request, active)
        try:
            result = await lab.accept_case(case_id, session_id=body.session_id, note=body.note)
        except (NotFoundError, TenantScopeError) as exc:
            raise HTTPException(status_code=404, detail="agent lab case not found") from exc
        return JSONResponse(content=_jsonable(result), status_code=status.HTTP_201_CREATED)

    @app.post("/v1/admin/lab/candidates/{candidate_id}/approve", include_in_schema=False)
    async def agent_lab_approve_candidate(
        candidate_id: UUID,
        body: AgentLabCandidateDecisionRequest,
        request: Request,
        active: AppContainer = Depends(get_container),
    ) -> JSONResponse:
        lab = _lab_service(request, active)
        try:
            result = await lab.decide_candidate(
                candidate_id,
                session_id=body.session_id,
                approved=True,
                note=body.note,
            )
        except (NotFoundError, TenantScopeError) as exc:
            raise HTTPException(status_code=404, detail="agent lab candidate not found") from exc
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return JSONResponse(content=_jsonable(result))

    @app.post("/v1/admin/lab/candidates/{candidate_id}/reject", include_in_schema=False)
    async def agent_lab_reject_candidate(
        candidate_id: UUID,
        body: AgentLabCandidateDecisionRequest,
        request: Request,
        active: AppContainer = Depends(get_container),
    ) -> JSONResponse:
        lab = _lab_service(request, active)
        try:
            result = await lab.decide_candidate(
                candidate_id,
                session_id=body.session_id,
                approved=False,
                note=body.note,
            )
        except (NotFoundError, TenantScopeError) as exc:
            raise HTTPException(status_code=404, detail="agent lab candidate not found") from exc
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return JSONResponse(content=_jsonable(result))

    @app.post("/v1/admin/lab/candidates/{candidate_id}/release", include_in_schema=False)
    async def agent_lab_release(
        candidate_id: UUID,
        body: AgentLabReleaseRequest,
        request: Request,
        active: AppContainer = Depends(get_container),
    ) -> JSONResponse:
        lab = _lab_service(request, active)
        try:
            result = await lab.record_release(
                candidate_id,
                session_id=body.session_id,
                status=body.status,
                commit=body.commit,
                review_url=str(body.review_url),
                deployment_url=str(body.deployment_url) if body.deployment_url else None,
                rollback_commit=body.rollback_commit,
            )
        except (NotFoundError, TenantScopeError) as exc:
            raise HTTPException(status_code=404, detail="agent lab candidate not found") from exc
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return JSONResponse(content=_jsonable(result))

    @app.get("/v1/admin/costs", include_in_schema=False)
    async def admin_costs(
        request: Request,
        days: int = Query(default=30, ge=1, le=365),
        user_id: UUID | None = Query(default=None),
        provider: str | None = Query(default=None, max_length=100),
        task: str | None = Query(default=None, max_length=100),
        run_status: str | None = Query(default=None, alias="status", max_length=32),
        active: AppContainer = Depends(get_container),
    ) -> JSONResponse:
        _require_admin(request, settings)
        if active.session_factory is None:
            raise HTTPException(status_code=503, detail="admin cost reporting requires a database")
        report = await build_cost_report(
            active.session_factory,
            days=days,
            user_id=user_id,
            provider=provider,
            task=task,
            status=run_status,
        )
        return JSONResponse(content=report, headers={"Cache-Control": "no-store"})

    @app.get("/v1/admin/runs/{run_id}", include_in_schema=False)
    async def admin_run_trace(
        request: Request,
        run_id: UUID,
        active: AppContainer = Depends(get_container),
    ) -> JSONResponse:
        _require_admin(request, settings)
        if active.session_factory is None:
            raise HTTPException(status_code=503, detail="admin trace reporting requires a database")
        trace = await build_run_trace(active.session_factory, run_id)
        if trace is None:
            raise HTTPException(status_code=404, detail="run not found")
        return JSONResponse(content=trace, headers={"Cache-Control": "no-store"})

    @app.get("/ready", tags=["system"])
    async def ready(active: AppContainer = Depends(get_container)) -> JSONResponse:
        from vayca_agent.services.readiness import check_readiness

        checks = await check_readiness(active)
        healthy = all(value == "ok" for value in checks.values())
        return JSONResponse(
            {
                "status": "ready" if healthy else "not_ready",
                "service": str(getattr(settings, "app_name", "vayca-agent")),
                "checks": checks,
            },
            status_code=200 if healthy else 503,
        )

    @app.get("/v1/capabilities", tags=["agent"])
    async def list_capabilities(
        request: Request,
        active: AppContainer = Depends(get_container),
    ) -> Any:
        await _authorize(request, active)
        from vayca_agent.services.capabilities import SOCIAL_CAPABILITIES

        return {"capabilities": SOCIAL_CAPABILITIES.describe()}

    @app.post("/v1/channel-links/whatsapp", tags=["agent"])
    async def create_whatsapp_link(
        body: WhatsAppLinkRequest,
        request: Request,
        active: AppContainer = Depends(get_container),
    ) -> Any:
        if not (_secret_value(active.settings.internal_api_key) or "").strip():
            raise HTTPException(
                status_code=503, detail="account linking requires private authentication"
            )
        scope = await _authorize(request, active)
        result = await _call(
            active, "create_whatsapp_link", scope.tenant_id, scope.user_id, body.expected_phone
        )
        return JSONResponse(content=_jsonable(result), headers={"Cache-Control": "no-store"})

    @app.post("/v1/messages", tags=["agent"])
    async def post_message(
        body: MessageRequest,
        request: Request,
        active: AppContainer = Depends(get_container),
    ) -> Any:
        scope = await _authorize(request, active)
        envelope = _message_envelope(body, scope)
        thread_id = _thread_id(
            body.thread_id, body.conversation_id, body.external_thread_id, "private"
        )
        result = await _call(active, "process_message", envelope, thread_id=thread_id)
        if isinstance(result, Mapping) and result.get("delivery") == "private":
            return JSONResponse(
                content=_jsonable(result),
                status_code=202 if result["status"] in {"queued", "pending", "running"} else 200,
                headers={"Cache-Control": "no-store", "Location": result["status_url"]},
            )
        return _response(result)

    @app.get("/v1/message-jobs/{work_id}", tags=["agent"])
    async def get_message_job(
        work_id: UUID,
        request: Request,
        active: AppContainer = Depends(get_container),
    ) -> Any:
        scope = await _authorize(request, active)
        result = await _call(active, "get_message_job", scope.tenant_id, scope.user_id, work_id)
        return JSONResponse(content=_jsonable(result), headers={"Cache-Control": "no-store"})

    @app.post("/v1/events", tags=["agent"])
    async def post_event(
        body: EventRequest,
        request: Request,
        active: AppContainer = Depends(get_container),
    ) -> Any:
        scope = await _authorize(request, active)
        event = _external_event(body, scope)
        thread_id = _thread_id(body.thread_id, body.external_event_id)
        result = await _call(active, "process_event", event, thread_id=thread_id)
        if isinstance(result, Mapping) and result.get("delivery") == "private":
            return JSONResponse(
                content=_jsonable(result),
                status_code=202 if result["status"] in {"queued", "pending", "running"} else 200,
                headers={"Cache-Control": "no-store", "Location": result["status_url"]},
            )
        return _response(result)

    @app.get("/v1/telemetry", tags=["operations"])
    async def get_telemetry(
        request: Request,
        limit: int = Query(default=50, ge=1, le=100),
        active: AppContainer = Depends(get_container),
    ) -> Any:
        # Operator-only: unlike development convenience routes, always require a key.
        if not _secret_value(active.settings.internal_api_key):
            raise HTTPException(status_code=503, detail="operator API key is not configured")
        scope = await _authorize(request, active)
        return _response(
            await _call(active, "get_telemetry", scope.tenant_id, scope.user_id, limit)
        )

    @app.get("/v1/agent-runs/{run_id}", tags=["operations"])
    async def get_agent_run(
        run_id: UUID,
        request: Request,
        active: AppContainer = Depends(get_container),
    ) -> Any:
        if not _secret_value(active.settings.internal_api_key):
            raise HTTPException(status_code=503, detail="operator API key is not configured")
        scope = await _authorize(request, active)
        result = await _call(active, "get_agent_run", scope.tenant_id, scope.user_id, run_id)
        if result is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="run not found")
        return _response(result)

    @app.get("/v1/agent-metrics", tags=["operations"])
    async def get_agent_metrics(
        request: Request,
        limit: int = Query(default=1000, ge=1, le=5000),
        active: AppContainer = Depends(get_container),
    ) -> Any:
        if not _secret_value(active.settings.internal_api_key):
            raise HTTPException(status_code=503, detail="operator API key is not configured")
        scope = await _authorize(request, active)
        return _response(
            await _call(active, "get_agent_metrics", scope.tenant_id, scope.user_id, limit)
        )

    @app.get("/v1/trips/{trip_id}", tags=["trips"])
    async def get_trip(
        trip_id: UUID,
        request: Request,
        active: AppContainer = Depends(get_container),
    ) -> Any:
        scope = await _authorize(request, active)
        result = await _call(active, "get_trip", scope.tenant_id, scope.user_id, trip_id)
        if result is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="trip not found")
        return _response(result)

    @app.post("/v1/trips/{trip_id}/shares", tags=["sharing"])
    async def create_trip_share(
        trip_id: UUID,
        body: ShareCreateRequest,
        request: Request,
        active: AppContainer = Depends(get_container),
    ) -> Any:
        from vayca_agent.services.social import create_share

        scope = await _authorize(request, active)
        coordinator = getattr(active.coordinator, "coordinator", active.coordinator)
        try:
            async with coordinator._unit_of_work() as uow:
                result = await create_share(
                    uow.repository,
                    scope.tenant_id,
                    scope.user_id,
                    trip_id,
                    permissions={
                        **body.permissions,
                        "edit": body.mode == "edit" or body.permissions.get("edit", False),
                    },
                    expires_in=timedelta(seconds=body.expires_in_seconds),
                    max_claims=body.max_claims,
                    intended_person_id=body.intended_person_id,
                    recipient_binding=body.recipient_binding,
                    channel=body.channel,
                    include_dates=body.include_dates,
                    idempotency_key=str(body.request_id) if body.request_id else None,
                )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        token = result.pop("token", None)
        result.pop("grant_id", None)
        if token:
            result["share_url"] = str(request.base_url).rstrip("/") + f"/v1/shares/{token}"
        return JSONResponse(content=_jsonable(result), headers={"Cache-Control": "no-store"})

    @app.get("/v1/me/shared-trips", tags=["sharing"])
    async def get_shared_trips(
        request: Request,
        active: AppContainer = Depends(get_container),
    ) -> Any:
        from vayca_agent.services.social import list_shared_trips

        scope = await _authorize(request, active)
        coordinator = getattr(active.coordinator, "coordinator", active.coordinator)
        async with coordinator._unit_of_work() as uow:
            result = await list_shared_trips(uow.repository, scope.tenant_id, scope.user_id)
        return JSONResponse(content=_jsonable(result), headers={"Cache-Control": "no-store"})

    @app.post("/v1/trips/{trip_id}/access-sessions", tags=["sharing"])
    async def create_trip_access_session(
        trip_id: UUID,
        body: AccessSessionRequest,
        request: Request,
        active: AppContainer = Depends(get_container),
    ) -> Any:
        from vayca_agent.services.social import create_access_session

        scope = await _authorize(request, active)
        coordinator = getattr(active.coordinator, "coordinator", active.coordinator)
        try:
            async with coordinator._unit_of_work() as uow:
                result = await create_access_session(
                    uow.repository,
                    scope.tenant_id,
                    scope.user_id,
                    trip_id,
                    mode=body.mode,
                    expires_in=timedelta(seconds=body.expires_in_seconds),
                )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        token = result.pop("token")
        result["access_url"] = (
            str(request.base_url).rstrip("/") + f"/itinerary?trip={trip_id}#{token}"
        )
        return JSONResponse(content=_jsonable(result), headers={"Cache-Control": "no-store"})

    @app.get("/v1/shares/{token}", tags=["sharing"])
    async def preview_trip_share(
        token: str,
        active: AppContainer = Depends(get_container),
    ) -> Any:
        from vayca_agent.services.social import preview_share

        coordinator = getattr(active.coordinator, "coordinator", active.coordinator)
        async with coordinator._unit_of_work() as uow:
            result = await preview_share(uow.repository, token)
        return JSONResponse(content=_jsonable(result), headers={"Cache-Control": "no-store"})

    @app.post("/v1/shares/{token}/claim", tags=["sharing"])
    async def claim_trip_share(
        token: str,
        body: ShareClaimRequest,
        request: Request,
        active: AppContainer = Depends(get_container),
    ) -> Any:
        from vayca_agent.services.social import claim_share

        scope = await _authorize(request, active)
        coordinator = getattr(active.coordinator, "coordinator", active.coordinator)
        async with coordinator._unit_of_work() as uow:
            result = await claim_share(
                uow.repository,
                scope.tenant_id,
                scope.user_id,
                token,
                recipient_binding=body.recipient_binding,
            )
        return JSONResponse(content=_jsonable(result), headers={"Cache-Control": "no-store"})

    @app.post("/v1/shares/{token}/join", tags=["sharing"])
    async def join_trip_share(
        token: str,
        body: ShareClaimRequest,
        request: Request,
        active: AppContainer = Depends(get_container),
    ) -> Any:
        from vayca_agent.services.social import claim_share

        scope = await _authorize(request, active)
        coordinator = getattr(active.coordinator, "coordinator", active.coordinator)
        async with coordinator._unit_of_work() as uow:
            result = await claim_share(
                uow.repository,
                scope.tenant_id,
                scope.user_id,
                token,
                recipient_binding=body.recipient_binding,
                join=True,
            )
        return JSONResponse(content=_jsonable(result), headers={"Cache-Control": "no-store"})

    @app.delete("/v1/shares/{token}", tags=["sharing"])
    async def revoke_trip_share(
        token: str,
        request: Request,
        active: AppContainer = Depends(get_container),
    ) -> Any:
        from vayca_agent.services.social import revoke_share

        scope = await _authorize(request, active)
        coordinator = getattr(active.coordinator, "coordinator", active.coordinator)
        async with coordinator._unit_of_work() as uow:
            result = await revoke_share(uow.repository, scope.tenant_id, scope.user_id, token)
        return JSONResponse(content=_jsonable(result), headers={"Cache-Control": "no-store"})

    @app.get("/v1/trips/{trip_id}/access", tags=["sharing"])
    async def get_trip_access(
        trip_id: UUID,
        request: Request,
        active: AppContainer = Depends(get_container),
    ) -> Any:
        from vayca_agent.services.social import list_trip_access

        scope = await _authorize(request, active)
        coordinator = getattr(active.coordinator, "coordinator", active.coordinator)
        async with coordinator._unit_of_work() as uow:
            result = await list_trip_access(uow.repository, scope.tenant_id, scope.user_id, trip_id)
        return JSONResponse(content=_jsonable(result), headers={"Cache-Control": "no-store"})

    @app.delete("/v1/trips/{trip_id}/access/{access_user_id}", tags=["sharing"])
    async def revoke_trip_access(
        trip_id: UUID,
        access_user_id: UUID,
        request: Request,
        active: AppContainer = Depends(get_container),
    ) -> Any:
        from vayca_agent.services.social import revoke_access

        scope = await _authorize(request, active)
        coordinator = getattr(active.coordinator, "coordinator", active.coordinator)
        async with coordinator._unit_of_work() as uow:
            result = await revoke_access(
                uow.repository, scope.tenant_id, scope.user_id, trip_id, access_user_id
            )
        return JSONResponse(content=_jsonable(result), headers={"Cache-Control": "no-store"})

    @app.post("/v1/trips/{trip_id}/save", tags=["sharing"])
    async def save_shared_trip(
        trip_id: UUID,
        request: Request,
        active: AppContainer = Depends(get_container),
    ) -> Any:
        from vayca_agent.services.social import save_trip

        scope = await _authorize(request, active)
        coordinator = getattr(active.coordinator, "coordinator", active.coordinator)
        async with coordinator._unit_of_work() as uow:
            result = await save_trip(uow.repository, scope.tenant_id, scope.user_id, trip_id)
        return JSONResponse(content=_jsonable(result), headers={"Cache-Control": "no-store"})

    @app.post("/v1/trips/{trip_id}/copy", tags=["sharing"])
    async def copy_shared_trip(
        trip_id: UUID,
        body: TripCopyRequest,
        request: Request,
        active: AppContainer = Depends(get_container),
    ) -> Any:
        from vayca_agent.services.social import copy_trip

        scope = await _authorize(request, active)
        coordinator = getattr(active.coordinator, "coordinator", active.coordinator)
        try:
            async with coordinator._unit_of_work() as uow:
                result = await copy_trip(
                    uow.repository,
                    scope.tenant_id,
                    scope.user_id,
                    trip_id,
                    name=body.name,
                    request_id=body.request_id,
                    starts_on=body.starts_on,
                    ends_on=body.ends_on,
                    base_area=body.base_area,
                    pace=body.pace,
                )
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        return JSONResponse(content=_jsonable(result), headers={"Cache-Control": "no-store"})

    @app.post("/v1/trips/{trip_id}/join", tags=["sharing"])
    async def join_trip_by_share(
        trip_id: UUID,
        body: TripJoinRequest,
        request: Request,
        active: AppContainer = Depends(get_container),
    ) -> Any:
        from vayca_agent.services.social import join_trip

        scope = await _authorize(request, active)
        coordinator = getattr(active.coordinator, "coordinator", active.coordinator)
        async with coordinator._unit_of_work() as uow:
            result = await join_trip(
                uow.repository,
                scope.tenant_id,
                scope.user_id,
                trip_id,
                body.share_token,
                recipient_binding=body.recipient_binding,
            )
        return JSONResponse(content=_jsonable(result), headers={"Cache-Control": "no-store"})

    @app.post("/v1/trips/{trip_id}/people", tags=["social"])
    async def add_trip_person_record(
        trip_id: UUID,
        body: TripPersonRequest,
        request: Request,
        active: AppContainer = Depends(get_container),
    ) -> Any:
        from vayca_agent.services.social import add_trip_person

        scope = await _authorize(request, active)
        coordinator = getattr(active.coordinator, "coordinator", active.coordinator)
        async with coordinator._unit_of_work() as uow:
            result = await add_trip_person(
                uow.repository,
                scope.tenant_id,
                scope.user_id,
                trip_id,
                body.person_id,
                role=body.role,
            )
        return JSONResponse(content=_jsonable(result), headers={"Cache-Control": "no-store"})

    @app.post("/v1/people", tags=["social"])
    async def create_person_record(
        body: PersonCreateRequest,
        request: Request,
        active: AppContainer = Depends(get_container),
    ) -> Any:
        from vayca_agent.services.social import create_person

        scope = await _authorize(request, active)
        coordinator = getattr(active.coordinator, "coordinator", active.coordinator)
        try:
            async with coordinator._unit_of_work() as uow:
                person = await create_person(
                    uow.repository,
                    scope.tenant_id,
                    scope.user_id,
                    body.display_name,
                    metadata=body.metadata,
                )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return JSONResponse(
            content=_jsonable(
                {
                    "person_id": person.id,
                    "display_name": person.display_name,
                    "status": person.status,
                }
            ),
            headers={"Cache-Control": "no-store"},
        )

    @app.post("/v1/friend-requests", tags=["social"])
    async def create_friend_request(
        body: FriendRequestCreate,
        request: Request,
        active: AppContainer = Depends(get_container),
    ) -> Any:
        from vayca_agent.services.social import request_friendship

        scope = await _authorize(request, active)
        coordinator = getattr(active.coordinator, "coordinator", active.coordinator)
        async with coordinator._unit_of_work() as uow:
            result = await request_friendship(
                uow.repository,
                scope.tenant_id,
                scope.user_id,
                body.recipient_person_id,
                source_trip_id=body.source_trip_id,
                source_share_grant_id=body.source_share_grant_id,
            )
        return JSONResponse(content=_jsonable(result), headers={"Cache-Control": "no-store"})

    @app.post("/v1/friend-requests/{request_id}/accept", tags=["social"])
    async def accept_friend_request(
        request_id: UUID,
        request: Request,
        active: AppContainer = Depends(get_container),
    ) -> Any:
        from vayca_agent.services.social import decide_friend_request

        scope = await _authorize(request, active)
        coordinator = getattr(active.coordinator, "coordinator", active.coordinator)
        async with coordinator._unit_of_work() as uow:
            result = await decide_friend_request(
                uow.repository, scope.tenant_id, scope.user_id, request_id, accept=True
            )
        return JSONResponse(content=_jsonable(result), headers={"Cache-Control": "no-store"})

    @app.post("/v1/friend-requests/{request_id}/decline", tags=["social"])
    async def decline_friend_request(
        request_id: UUID,
        request: Request,
        active: AppContainer = Depends(get_container),
    ) -> Any:
        from vayca_agent.services.social import decide_friend_request

        scope = await _authorize(request, active)
        coordinator = getattr(active.coordinator, "coordinator", active.coordinator)
        async with coordinator._unit_of_work() as uow:
            result = await decide_friend_request(
                uow.repository, scope.tenant_id, scope.user_id, request_id, accept=False
            )
        return JSONResponse(content=_jsonable(result), headers={"Cache-Control": "no-store"})

    @app.get("/v1/weather", tags=["tools"])
    @app.get("/api/weather", tags=["tools"], include_in_schema=False)
    async def get_weather(
        request: Request,
        location: str = Query(..., min_length=1, max_length=300),
        date_value: str | None = Query(default=None, alias="date", max_length=10),
        days: int = Query(default=1, ge=1, le=14),
        active: AppContainer = Depends(get_container),
    ) -> Any:
        await _authorize(request, active)
        target_date = None
        if date_value is not None:
            try:
                target_date = date.fromisoformat(date_value)
            except ValueError as exc:
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                    detail="date must use YYYY-MM-DD",
                ) from exc
        result = await _call(active, "get_weather", location, date=target_date, days=days)
        return _response(result)

    @app.get("/v1/flights/status", tags=["tools"])
    @app.get("/api/flights/status", tags=["tools"], include_in_schema=False)
    async def get_flight_status(
        request: Request,
        airline: str = Query(..., min_length=2, max_length=3),
        flight_number: str = Query(..., alias="flightNumber", min_length=1, max_length=4),
        date_value: str = Query(..., alias="date", min_length=10, max_length=10),
        active: AppContainer = Depends(get_container),
    ) -> Any:
        await _authorize(request, active)
        try:
            departure_date = date.fromisoformat(date_value)
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="date must use YYYY-MM-DD",
            ) from exc
        result = await _call(
            active,
            "get_flight_status",
            airline,
            flight_number,
            departure_date,
        )
        if result is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail={
                    "code": "FLIGHT_NOT_FOUND",
                    "message": "No matching flight was found.",
                    "retryable": False,
                },
            )
        return _response(result)

    @app.post("/v1/approvals/{approval_id}/respond", tags=["approvals"])
    async def respond_to_approval(
        approval_id: UUID,
        body: ApprovalResponse,
        request: Request,
        active: AppContainer = Depends(get_container),
    ) -> Any:
        scope = await _authorize(request, active)
        command: Command = Command(resume=body.resume_value())
        result = await _call(
            active,
            "resume_approval",
            scope.tenant_id,
            scope.user_id,
            approval_id,
            command,
        )
        if isinstance(result, Mapping) and result.get("delivery") == "private":
            return JSONResponse(
                content=_jsonable(result),
                status_code=202 if result["status"] in {"queued", "pending", "running"} else 200,
                headers={"Cache-Control": "no-store", "Location": result["status_url"]},
            )
        return _response(result)

    @app.post("/webhooks/loopmessage", tags=["webhooks"])
    async def loopmessage_webhook(
        request: Request, active: AppContainer = Depends(get_container)
    ) -> Any:
        try:
            payload = await _read_json(request)
            verifier = active.loopmessage_verifier
            if verifier is None:
                adapter = (
                    active.channel_registry.get("loopmessage")
                    if active.channel_registry is not None
                    else None
                )
                verifier = getattr(adapter, "require_webhook_auth", None)
            if verifier is None:

                def verifier(headers: Mapping[str, str]) -> None:
                    require_loopmessage_webhook_auth(
                        headers, getattr(active.settings, "loopmessage_webhook_token", None)
                    )

            verified = await _maybe_await(verifier(request.headers))
            if verified is False:
                raise LoopMessageWebhookAuthError("invalid LoopMessage webhook authorization")
        except (LoopMessageWebhookAuthError, ValueError) as exc:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=str(exc)) from exc
        if payload.get("event") != "message_inbound":
            return {
                "accepted": True,
                "ignored": True,
                "event": str(payload.get("event") or "unknown"),
            }
        # Provider authentication proves delivery; the signed principal binds it to an account.
        scope = _scope(request, active.settings)
        delivery_id = str(
            payload.get("webhook_id")
            or payload.get("delivery_id")
            or _header(request, "x-webhook-id")
            or payload.get("message_id")
            or ""
        ).strip()
        if not delivery_id:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="webhook_id is required"
            )
        try:
            envelope = normalize_loopmessage_inbound(
                payload,
                tenant_id=scope.tenant_id,
                user_id=scope.user_id,
                delivery_id=delivery_id,
            )
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)
            ) from exc
        thread_id = _thread_id(envelope.external_thread_id, delivery_id)
        result = await _call(
            active,
            "process_webhook",
            provider="loopmessage",
            webhook_id=delivery_id,
            payload=payload,
            envelope=envelope,
            thread_id=thread_id,
        )
        return _response(result)

    @app.get("/webhooks/whatsapp", tags=["webhooks"])
    async def whatsapp_webhook_verification(
        request: Request,
        active: AppContainer = Depends(get_container),
    ) -> PlainTextResponse:
        adapter = (
            active.channel_registry.get("whatsapp") if active.channel_registry is not None else None
        )
        if adapter is None:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="WhatsApp adapter is not configured",
            )
        try:
            challenge = adapter.verify_challenge(
                request.query_params.get("hub.mode"),
                request.query_params.get("hub.verify_token"),
                request.query_params.get("hub.challenge", ""),
            )
        except WhatsAppWebhookAuthError as exc:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="invalid WhatsApp verification token",
            ) from exc
        return PlainTextResponse(challenge)

    @app.post("/webhooks/whatsapp", tags=["webhooks"])
    async def whatsapp_webhook(
        request: Request,
        active: AppContainer = Depends(get_container),
    ) -> Any:
        adapter = (
            active.channel_registry.get("whatsapp") if active.channel_registry is not None else None
        )
        if adapter is None:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="WhatsApp adapter is not configured",
            )
        raw_body = await request.body()
        try:
            adapter.require_webhook_auth(raw_body, request.headers)
        except WhatsAppWebhookAuthError as exc:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="invalid WhatsApp webhook signature",
            ) from exc
        payload = await _read_json(request)
        scope = _whatsapp_scope(request, active.settings)
        from vayca_agent.channels.whatsapp import normalize_whatsapp_statuses

        status_updates = 0
        if callable(getattr(active.coordinator, "record_whatsapp_status", None)):
            for message_id, recipient, delivery_status in normalize_whatsapp_statuses(
                payload, adapter.phone_number_id
            ):
                await _call(
                    active,
                    "record_whatsapp_status",
                    scope.tenant_id,
                    message_id,
                    recipient,
                    delivery_status,
                )
                status_updates += 1
        envelopes = adapter.normalize_inbound(
            payload,
            tenant_id=scope.tenant_id,
            user_id=scope.user_id,
        )
        results = []
        for envelope in envelopes:
            result = await _call(
                active,
                "process_webhook",
                provider="whatsapp",
                webhook_id=envelope.external_message_id,
                payload=payload,
                envelope=envelope,
                thread_id=_thread_id(envelope.external_thread_id),
            )
            results.append(result)
        return _response(
            {
                "accepted": True,
                "processed": sum(
                    isinstance(result, Mapping) and result.get("status") == "completed"
                    for result in results
                ),
                "queued": sum(
                    isinstance(result, Mapping)
                    and result.get("status") in {"queued", "pending", "running"}
                    for result in results
                ),
                "status_updates": status_updates,
                "ignored": not results and not status_updates,
                "results": results,
            }
        )

    @app.post("/webhooks/resend", tags=["webhooks"])
    async def resend_webhook(
        request: Request, active: AppContainer = Depends(get_container)
    ) -> Any:
        raw_body = await request.body()
        verifier = active.resend_verifier
        if verifier is None:
            adapter = (
                active.channel_registry.get("resend")
                if active.channel_registry is not None
                else None
            )
            verifier = getattr(adapter, "verify_webhook", None)
        if verifier is None:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Resend webhook verifier is not configured",
            )
        try:
            verified = await _maybe_await(verifier(raw_body, request.headers))
        except (ResendWebhookVerificationError, ValueError) as exc:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED, detail="invalid Resend webhook signature"
            ) from exc
        if not isinstance(verified, Mapping):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="verified Resend payload must be an object",
            )
        delivery_id = resend_delivery_id(request.headers)
        if not delivery_id:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST, detail="svix-id is required"
            )
        # Provider authentication proves delivery; the signed principal binds it to an account.
        scope = _scope(request, active.settings)
        try:
            envelope = normalize_resend_inbound(
                verified,
                tenant_id=scope.tenant_id,
                user_id=scope.user_id,
                delivery_id=delivery_id,
            )
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)
            ) from exc
        thread_id = _thread_id(envelope.external_thread_id, delivery_id)
        result = await _call(
            active,
            "process_webhook",
            provider="resend",
            webhook_id=delivery_id,
            payload=verified,
            envelope=envelope,
            thread_id=thread_id,
        )
        return _response(result)

    from vayca_agent.api.itinerary import router as itinerary_router
    from vayca_agent.api.places import router as places_router
    from vayca_agent.api.vision_boards import router as vision_boards_router

    app.include_router(itinerary_router)
    app.include_router(places_router)
    app.include_router(vision_boards_router)
    return app


app = create_app()

build_app = create_app

__all__ = ["app", "build_app", "create_app"]
