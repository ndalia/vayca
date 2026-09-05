"""Async SQLAlchemy engine and unit-of-work primitives."""

from __future__ import annotations

import os
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from typing import Any

from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

DEFAULT_DATABASE_URL = "postgresql+psycopg://vayca:vayca@localhost:54329/vayca"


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

    async def __aenter__(self) -> UnitOfWork:
        from .repositories import Repository

        self.session = self._session_factory()
        self.repository = Repository(self.session)
        self.repo = self.repository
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
