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
from sqlalchemy import event
from sqlalchemy.engine.interfaces import AdaptedConnection
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

_ASYNC_DRIVER = "postgresql+asyncpg"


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


def create_session_factory(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    """Build an async session factory bound to ``engine``."""
    return async_sessionmaker(engine, expire_on_commit=False)


async def get_session() -> AsyncGenerator[AsyncSession]:
    """Yield an :class:`AsyncSession`, closing it when the request finishes.

    This is the FastAPI dependency used by routes; the engine and session
    factory are created on first use so importing the module never connects.
    """
    factory = create_session_factory(create_engine())
    async with factory() as session:
        yield session
