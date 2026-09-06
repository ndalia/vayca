"""Async SQLAlchemy engine and unit-of-work primitives."""

from __future__ import annotations

import os
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from contextvars import ContextVar
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

DEFAULT_DATABASE_URL = "postgresql+psycopg://vayca:vayca@localhost:54329/vayca"

# Server-only task context; never reconstructed from inbound metadata.
active_inbox: ContextVar[tuple[UUID, UUID, UUID, UUID] | None] = ContextVar(
    "active_inbox", default=None
)


class InboxLeaseLost(RuntimeError):
    """A stale worker cannot make another canonical write."""


async def check_inbox_claim(session):
    scope = active_inbox.get()
    if scope is None:
        return None
    from .models import InboundWork

    tenant, user, work_id, claim = scope
    row = await session.scalar(
        select(InboundWork)
        .where(
            InboundWork.tenant_id == tenant,
            InboundWork.user_id == user,
            InboundWork.id == work_id,
        )
        .with_for_update()
    )
    if (
        row is None
        or row.status != "running"
        or row.claim_token != claim
        or row.lease_expires_at <= datetime.now(UTC)
    ):
        raise InboxLeaseLost("inbox lease is no longer owned")
    return row


def normalize_database_url(database_url: str | None = None) -> str:
    """Return a SQLAlchemy async URL from a standard ``DATABASE_URL`` value."""

    url = database_url or os.environ.get("DATABASE_URL") or DEFAULT_DATABASE_URL
    if url.startswith("postgres://"):
        return "postgresql+psycopg://" + url.removeprefix("postgres://")
    if url.startswith("postgresql://"):
        return "postgresql+psycopg://" + url.removeprefix("postgresql://")
    if url.startswith("postgresql+asyncpg://"):
        return "postgresql+psycopg://" + url.removeprefix("postgresql+asyncpg://")
    if url.startswith("postgresql+psycopg2://"):
        return "postgresql+psycopg://" + url.removeprefix("postgresql+psycopg2://")
    return url


def create_engine(
    database_url: str | None = None,
    **engine_kwargs: Any,
) -> AsyncEngine:
    """Create an async engine without opening a connection."""

    engine_kwargs.setdefault("pool_pre_ping", True)
    return create_async_engine(normalize_database_url(database_url), **engine_kwargs)


def create_session_factory(
    engine: AsyncEngine | None = None,
    database_url: str | None = None,
    **engine_kwargs: Any,
) -> async_sessionmaker[AsyncSession]:
    """Create the service's non-expiring async session factory."""

    return async_sessionmaker(
        engine or create_engine(database_url, **engine_kwargs),
        expire_on_commit=False,
        autoflush=False,
    )


class UnitOfWork:
    """Commit or roll back one cohesive persistence operation."""

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession] | Callable[[], AsyncSession],
    ) -> None:
        self._session_factory = session_factory
        self.session: AsyncSession | None = None
        self.repository: Any = None
        self.repo: Any = None
        self.enforce_inbox = False

    async def __aenter__(self) -> UnitOfWork:
        from .repositories import Repository

        self.session = self._session_factory()
        self.repository = Repository(self.session)
        self.repo = self.repository
        if self.enforce_inbox:
            try:
                await check_inbox_claim(self.session)
            except BaseException:
                await self.session.close()
                raise
        return self

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        assert self.session is not None
        try:
            if exc_type is None:
                await self.session.commit()
            else:
                await self.session.rollback()
        finally:
            await self.session.close()


@asynccontextmanager
async def session_scope(
    session_factory: async_sessionmaker[AsyncSession],
) -> AsyncIterator[AsyncSession]:
    """Yield a session and commit it only after the caller succeeds."""

    async with session_factory() as session:
        try:
            yield session
        except BaseException:
            await session.rollback()
            raise
        else:
            await session.commit()


__all__ = [
    "DEFAULT_DATABASE_URL",
    "UnitOfWork",
    "create_engine",
    "create_session_factory",
    "normalize_database_url",
    "session_scope",
]
