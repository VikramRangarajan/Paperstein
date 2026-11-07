"""Async database engine, session factory, and ``DATABASE_URL`` handling.

Postgres is the only supported database in every environment; there is no
SQLite fallback. The connection string is read from ``DATABASE_URL`` and must be
a Postgres URL (``postgresql://...``). Construction is lazy: creating the async
engine does not open a connection, so building the engine never touches the
network until a session is actually used.
"""

import os
from collections.abc import AsyncGenerator

from pgvector.asyncpg import register_vector
from sqlalchemy import event, text
from sqlalchemy.engine.interfaces import AdaptedConnection
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlmodel import SQLModel

from app import models  # noqa: F401  (registers every table on SQLModel.metadata)

_ASYNC_DRIVER = "postgresql+asyncpg"

_engine: AsyncEngine | None = None
_session_factory: async_sessionmaker[AsyncSession] | None = None


def get_database_url() -> str:
    """Return the validated Postgres connection URL from the environment.

    Raises:
        RuntimeError: when ``DATABASE_URL`` is unset/empty, or when it is not a
            Postgres (``postgresql://``) connection string.
    """
    url = os.environ.get("DATABASE_URL", "")
    if not url:
        raise RuntimeError("DATABASE_URL required")
    if not url.startswith("postgresql://"):
        raise RuntimeError("Postgres connection string is required")
    return url


def _async_url(url: str) -> str:
    """Rewrite a ``postgresql://`` URL onto the async ``asyncpg`` driver."""
    return url.replace("postgresql://", f"{_ASYNC_DRIVER}://", 1)


def register_pgvector(engine: AsyncEngine) -> None:
    """Register the pgvector type for every new connection of ``engine``.

    Uses a ``connect`` event so the ``vector`` type is set up as connections are
    created, without opening one here.
    """

    @event.listens_for(engine.sync_engine, "connect")
    def _on_connect(dbapi_connection: AdaptedConnection, connection_record: object) -> None:
        dbapi_connection.run_async(register_vector)


def create_engine() -> AsyncEngine:
    """Create the async engine for the configured Postgres database.

    The engine is constructed lazily and does not connect until first use.
    """
    engine = create_async_engine(_async_url(get_database_url()))
    register_pgvector(engine)
    return engine


async def create_tables() -> None:
    """Enable pgvector and create every missing table (existing ones are left alone).

    Uses a short-lived engine *without* the pgvector ``connect`` hook: that hook
    fails with ``unknown type: public.vector`` until the extension exists, so the
    extension must be created on a plain connection first. ``create_all`` checks
    for each table before creating it, so this is safe to run on every startup.
    It does not alter existing tables; schema changes need a reset or migration.
    """
    engine = create_async_engine(_async_url(get_database_url()))
    try:
        async with engine.begin() as conn:
            await conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
            await conn.run_sync(SQLModel.metadata.create_all)
    finally:
        await engine.dispose()


def create_session_factory(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    """Build an async session factory bound to ``engine``."""
    return async_sessionmaker(engine, expire_on_commit=False)


def get_engine() -> AsyncEngine:
    """Return the shared async engine, creating it once on first use.

    The engine is cached as a module-level singleton so the connection pool is
    built a single time and reused across requests, rather than rebuilt on every
    session. Construction stays lazy: importing the module opens no connection.
    """
    global _engine
    if _engine is None:
        _engine = create_engine()
    return _engine


def get_session_factory() -> async_sessionmaker[AsyncSession]:
    """Return the shared session factory, creating it once on first use.

    The factory is cached as a module-level singleton bound to the shared engine
    so every request reuses the same engine and connection pool.
    """
    global _session_factory
    if _session_factory is None:
        _session_factory = create_session_factory(get_engine())
    return _session_factory


async def get_session() -> AsyncGenerator[AsyncSession]:
    """Yield an :class:`AsyncSession`, closing it when the request finishes.

    This is the FastAPI dependency used by routes; the shared engine and session
    factory are created on first use and reused thereafter, so importing the
    module never connects and no per-request pool is leaked.
    """
    factory = get_session_factory()
    async with factory() as session:
        yield session
