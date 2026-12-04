"""Async database engine, session factory, and ``DATABASE_URL`` handling.

Postgres is the only supported database in every environment; there is no
SQLite fallback. The connection string is read from ``DATABASE_URL`` and must be
a Postgres URL (``postgresql://...``). Construction is lazy: creating the async
engine does not open a connection, so building the engine never touches the
network until a session is actually used.
"""

import json
import os
from collections.abc import AsyncGenerator
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from uuid import UUID

from sqlalchemy import Connection, inspect, text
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
    """Rewrite a ``postgresql://`` URL onto the async ``asyncpg`` driver.

    Hosted Postgres (Neon, Supabase) hands out libpq URLs with ``sslmode`` and
    ``channel_binding``, which asyncpg rejects. ``sslmode`` becomes asyncpg's
    ``ssl`` and ``channel_binding`` is dropped.
    """
    parts = urlsplit(url.replace("postgresql://", f"{_ASYNC_DRIVER}://", 1))
    query = [
        ("ssl" if key == "sslmode" else key, value)
        for key, value in parse_qsl(parts.query)
        if key != "channel_binding"
    ]
    return urlunsplit(parts._replace(query=urlencode(query)))


def _json_serializer(value: object) -> str:
    """Encode JSONB values, writing UUIDs as strings.

    The default ``json.dumps`` raises ``TypeError`` on :class:`~uuid.UUID`, and
    :class:`~app.models.Report` stores experiment ids as ``list[UUID]``. They
    come back as strings, which the Pydantic response models parse into UUIDs.
    """
    return json.dumps(value, default=_encode_uuid)


def _encode_uuid(value: object) -> str:
    if isinstance(value, UUID):
        return str(value)
    raise TypeError(f"Object of type {type(value).__name__} is not JSON serializable")


def _connect_args(url: str) -> dict[str, object]:
    """Return asyncpg connect arguments for ``url``.

    Neon's pooled hosts (``-pooler``) go through PgBouncer in transaction mode,
    which cannot keep asyncpg's per-connection prepared statements, so their
    cache is turned off there. Direct connections keep the default.
    """
    host = urlsplit(url).hostname or ""
    return {"statement_cache_size": 0} if "-pooler." in host else {}


def create_engine() -> AsyncEngine:
    """Create the async engine for the configured Postgres database.

    The engine is constructed lazily and does not connect until first use.
    Vector columns need no per-connection setup: pgvector's SQLAlchemy
    ``Vector`` type encodes and decodes values as text. Registering pgvector's
    asyncpg binary codec as well breaks inserts, because that codec rejects the
    text the ``Vector`` type has already produced.
    """
    url = get_database_url()
    return create_async_engine(
        _async_url(url), json_serializer=_json_serializer, connect_args=_connect_args(url)
    )


def find_missing_columns(sync_conn: Connection) -> list[str]:
    """Return ``table.column`` names the models declare but the database lacks.

    ``create_all`` only creates missing *tables*; it never adds a column to a
    table that already exists. A database created before a model gained a column
    therefore keeps the old shape, and every query selecting that column then
    fails with an opaque 500. This compares each model table's columns with the
    live schema so :func:`create_tables` can fail fast with a clear message
    instead. Runs on a synchronous connection (via ``run_sync``); read-only.
    """
    inspector = inspect(sync_conn)
    missing: list[str] = []
    for table in SQLModel.metadata.sorted_tables:
        present = {column["name"] for column in inspector.get_columns(table.name)}
        missing.extend(
            f"{table.name}.{column.name}" for column in table.columns if column.name not in present
        )
    return missing


async def create_tables() -> None:
    """Enable pgvector, create every missing table, and verify existing ones match.

    ``create_all`` checks for each table before creating it, so this is safe to
    run on every startup. It does not alter existing tables, so afterwards the
    live schema is compared with the models and a stale database is reported
    loudly rather than failing later on the first query that touches a new
    column.

    Raises:
        RuntimeError: when an existing table lacks a column the models declare.
    """
    engine = create_async_engine(_async_url(get_database_url()))
    try:
        async with engine.begin() as conn:
            await conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
            await conn.run_sync(SQLModel.metadata.create_all)
            missing = await conn.run_sync(find_missing_columns)
    finally:
        await engine.dispose()
    if missing:
        raise RuntimeError(
            "Database schema is out of date: missing column(s) "
            f"{', '.join(missing)}. The app creates missing tables but never alters "
            "existing ones. Add the columns with ALTER TABLE, or for a throwaway dev "
            "database recreate it (`docker compose down -v`, then `docker compose up`)."
        )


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
