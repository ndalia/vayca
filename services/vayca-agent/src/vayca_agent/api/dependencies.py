"""Small dependency seams shared by the HTTP handlers and the runtime.

The API deliberately does not own domain services.  ``ApplicationCoordinator``
is the one application seam: its implementations persist canonical records
before invoking the resumable graph, and use the stored conversation/event
thread ID when doing so.  The production implementation is loaded lazily from
``vayca_agent.services.runtime`` by :mod:`vayca_agent.main`.

In development and tests, requests without identity headers use the two
documented fixture UUIDs below. Production callers must send a short-lived
``X-Vayca-Principal`` assertion issued by the trusted gateway.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import date
from typing import Any, Protocol
from uuid import UUID

from fastapi import Request
from langgraph.types import Command
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from vayca_agent.domain.events import ExternalEvent
from vayca_agent.domain.messages import IncomingEnvelope

type CoordinatorResult = Mapping[str, object]
type AsyncSessionFactory = async_sessionmaker[AsyncSession]

# These are intentionally stable, non-secret development-only identities.  A
# real request must supply authenticated tenant/user claims in staging/prod.
DEVELOPMENT_TENANT_ID = UUID("00000000-0000-0000-0000-000000000001")
DEVELOPMENT_USER_ID = UUID("00000000-0000-0000-0000-000000000002")


class ApplicationCoordinator(Protocol):
    """Application service seam used by the HTTP boundary.

    Implementations own persistence and graph orchestration.  In particular,
    ``process_webhook`` must durably and idempotently record the webhook plus
    its normalized message/event before invoking LangGraph; duplicate verified
    deliveries return a normal result and must not run graph work twice.
    """

    async def process_message(
        self,
        envelope: IncomingEnvelope,
        *,
        thread_id: str,
    ) -> CoordinatorResult:
        """Persist one inbound message, then invoke/resume its graph thread."""

    async def process_event(
        self,
        event: ExternalEvent,
        *,
        thread_id: str,
    ) -> CoordinatorResult:
        """Persist one external event, then invoke/resume its graph thread."""

    async def get_trip(
        self,
        tenant_id: UUID,
        user_id: UUID,
        trip_id: UUID,
    ) -> CoordinatorResult | None:
        """Return a tenant/user-authorized trip projection."""

    async def get_weather(
        self,
        location: str,
        *,
        date: date | str | None = None,
        days: int = 1,
    ) -> Any:
        """Return normalized weather through the configured provider service."""

    async def get_agent_run(
        self, tenant_id: UUID, user_id: UUID, run_id: UUID
    ) -> CoordinatorResult | None:
        """Return one owner-scoped observable agent trajectory."""

    async def get_agent_metrics(
        self, tenant_id: UUID, user_id: UUID, limit: int = 1000
    ) -> Mapping[str, object]:
        """Return owner-scoped aggregate model/run metrics."""

    async def get_flight_status(
        self,
        airline_code: str,
        flight_number: str,
        departure_date: date | str,
    ) -> Any:
        """Return normalized live status through the configured provider service."""

    async def resume_approval(
        self,
        tenant_id: UUID,
        user_id: UUID,
        approval_id: UUID,
        resume: Command,
    ) -> CoordinatorResult:
        """Resolve approval state and resume its stored graph thread."""

    async def process_webhook(
        self,
        *,
        provider: str,
        webhook_id: str,
        payload: Mapping[str, object],
        envelope: IncomingEnvelope,
        thread_id: str,
    ) -> CoordinatorResult:
        """Persist a verified webhook and normalized input before graph work."""


@dataclass(frozen=True, slots=True)
class RequestScope:
    """Trusted request identity extracted from a verified assertion or test fixture."""

    tenant_id: UUID
    user_id: UUID
    request_id: str


@dataclass(slots=True)
class AppContainer:
    """Runtime-owned resources exposed to request handlers.

    ``session_factory`` and ``checkpointer`` are passed through to the runtime
    factory.  Tests can construct this container with only a fake coordinator.
    """

    settings: Any
    coordinator: ApplicationCoordinator
    session_factory: AsyncSessionFactory | None = None
    checkpointer: Any | None = None
    channel_registry: Any | None = None
    loopmessage_verifier: Callable[[Mapping[str, str]], Any] | None = None
    resend_verifier: Callable[[bytes, Mapping[str, str]], Any] | None = None
    checkpoint_context: Any | None = None
    engine: Any | None = None
    owns_resources: bool = False
    _closed: bool = False

    async def aclose(self) -> None:
        """Close runtime callbacks, provider clients, checkpoint, and engine."""

        if self._closed:
            return
        self._closed = True
        close = getattr(self.coordinator, "aclose", None)
        if close is not None:
            result = close()
            if hasattr(result, "__await__"):
                await result

        registry = self.channel_registry
        adapters = getattr(registry, "_adapters", {}) if registry is not None else {}
        for adapter in adapters.values():
            close_adapter = getattr(adapter, "aclose", None)
            if close_adapter is None:
                continue
            result = close_adapter()
            if hasattr(result, "__await__"):
                await result

        context = self.checkpoint_context
        if context is not None:
            await context.__aexit__(None, None, None)
        if self.engine is not None:
            await self.engine.dispose()


def get_container(request: Request) -> AppContainer:
    """FastAPI dependency for the application container."""

    container = getattr(request.app.state, "container", None)
    if not isinstance(container, AppContainer):
        # Avoid importing the runtime or opening a database from a dependency.
        from fastapi import HTTPException

        raise HTTPException(status_code=503, detail="agent runtime is not ready")
    return container


__all__ = [
    "ApplicationCoordinator",
    "AppContainer",
    "AsyncSessionFactory",
    "CoordinatorResult",
    "DEVELOPMENT_TENANT_ID",
    "DEVELOPMENT_USER_ID",
    "RequestScope",
    "get_container",
]
