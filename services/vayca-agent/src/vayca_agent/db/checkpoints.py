"""LangGraph checkpoint setup, kept separate from application migrations."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from sqlalchemy.engine import make_url

from .session import normalize_database_url


def checkpoint_dsn(database_url: str | None = None) -> str:
    """Convert a SQLAlchemy URL to the psycopg conninfo used by LangGraph."""

    url = make_url(normalize_database_url(database_url))
    return url.set(drivername="postgresql").render_as_string(hide_password=False)


@asynccontextmanager
async def checkpoint_saver(
    database_url: str | None = None,
    *,
    pipeline: bool = False,
) -> AsyncIterator[AsyncPostgresSaver]:
    """Yield a saver; its setup owns only LangGraph checkpoint tables."""

    async with AsyncPostgresSaver.from_conn_string(
        checkpoint_dsn(database_url), pipeline=pipeline
    ) as saver:
        yield saver


async def setup_checkpoints(database_url: str | None = None) -> None:
    """Create/update LangGraph checkpoint tables, never application tables."""

    async with checkpoint_saver(database_url) as saver:
        await saver.setup()


__all__ = ["checkpoint_dsn", "checkpoint_saver", "setup_checkpoints"]
