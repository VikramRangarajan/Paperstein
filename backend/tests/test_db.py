"""Unit tests for ``app.db``: ``DATABASE_URL`` validation, engine/session
construction, the pgvector registration hook, and the ``get_session``
dependency.

These tests never open a live Postgres connection. ``create_async_engine``
constructs the engine lazily, and the connection-dependent paths (the pgvector
``connect`` hook and the ``get_session`` async generator) are exercised with
fakes/monkeypatching so the suite reaches 100% coverage without a database.
"""

import pytest
from sqlalchemy.ext.asyncio import create_async_engine

from app import db


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture(autouse=True)
def _reset_db_singletons() -> None:
    """Reset the module-level engine/factory caches so tests stay isolated."""
    db._engine = None
    db._session_factory = None


def test_missing_database_url_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DATABASE_URL", raising=False)
    with pytest.raises(RuntimeError, match="DATABASE_URL required"):
        db.get_database_url()


def test_empty_database_url_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", "")
    with pytest.raises(RuntimeError, match="DATABASE_URL required"):
        db.get_database_url()


def test_non_postgres_url_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", "mysql://user:pass@localhost/db")
    with pytest.raises(RuntimeError, match="Postgres connection string is required"):
        db.get_database_url()


def test_valid_postgres_url_returned(monkeypatch: pytest.MonkeyPatch) -> None:
    url = "postgresql://user:pass@localhost:5432/db"
    monkeypatch.setenv("DATABASE_URL", url)
    assert db.get_database_url() == url


def test_create_engine_uses_asyncpg_driver(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql://user:pass@localhost:5432/db")
    engine = db.create_engine()
    # Constructed lazily onto the async driver; no connection is opened.
    assert engine.url.drivername == "postgresql+asyncpg"
    assert engine.url.database == "db"


def test_create_session_factory_binds_engine(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql://user:pass@localhost:5432/db")
    engine = db.create_engine()
    factory = db.create_session_factory(engine)
    assert factory.kw["bind"] is engine


def test_get_engine_caches_singleton(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql://user:pass@localhost:5432/db")
    engine = db.get_engine()
    # Repeated calls reuse the same lazily built engine (and its pool).
    assert db.get_engine() is engine
    assert db._engine is engine


def test_get_session_factory_caches_singleton(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql://user:pass@localhost:5432/db")
    factory = db.get_session_factory()
    # Repeated calls reuse the same factory bound to the shared engine.
    assert db.get_session_factory() is factory
    assert db._session_factory is factory
    assert factory.kw["bind"] is db.get_engine()


class _FakeDBAPIConnection:
    """Records the callable passed to ``run_async`` without connecting."""

    def __init__(self) -> None:
        self.ran: object | None = None

    def run_async(self, fn: object) -> None:
        self.ran = fn


def test_register_pgvector_hook_fires_on_connect(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql://user:pass@localhost:5432/db")

    # Build a bare engine (SQLAlchemy may wire its own internal connect
    # listeners), then register pgvector and capture exactly the listener it
    # adds. Diffing the listener set is robust to the inner hook being renamed.
    engine = create_async_engine(db._async_url(db.get_database_url()))
    before = set(engine.sync_engine.pool.dispatch.connect)
    db.register_pgvector(engine)
    added = [fn for fn in engine.sync_engine.pool.dispatch.connect if fn not in before]
    assert len(added) == 1

    fake_conn = _FakeDBAPIConnection()
    # Run the pgvector "connect" listener against our fake connection, so the
    # hook is exercised without a live connection.
    added[0](fake_conn, object())

    assert fake_conn.ran is db.register_vector


class _FakeSession:
    def __init__(self) -> None:
        self.closed = False

    async def __aenter__(self) -> _FakeSession:
        return self

    async def __aexit__(self, *exc: object) -> None:
        self.closed = True


@pytest.mark.anyio
async def test_get_session_yields_and_closes(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_session = _FakeSession()

    monkeypatch.setattr(db, "get_session_factory", lambda: lambda: fake_session)

    agen = db.get_session()
    yielded = await agen.__anext__()
    assert yielded is fake_session
    assert fake_session.closed is False

    with pytest.raises(StopAsyncIteration):
        await agen.__anext__()
    assert fake_session.closed


class _FakeConn:
    """Records the SQL and sync callables run inside ``engine.begin()``."""

    def __init__(self) -> None:
        self.sql: list[str] = []
        self.synced: list[object] = []

    async def execute(self, statement: object) -> None:
        self.sql.append(str(statement))

    async def run_sync(self, fn: object) -> None:
        self.synced.append(fn)


class _FakeBegin:
    def __init__(self, conn: _FakeConn) -> None:
        self.conn = conn

    async def __aenter__(self) -> _FakeConn:
        return self.conn

    async def __aexit__(self, *exc: object) -> None:
        return None


class _FakeEngine:
    def __init__(self, fail: bool = False) -> None:
        self.conn = _FakeConn()
        self.fail = fail
        self.disposed = False
        self.url: str | None = None

    def begin(self) -> _FakeBegin:
        if self.fail:
            raise ConnectionError("db down")
        return _FakeBegin(self.conn)

    async def dispose(self) -> None:
        self.disposed = True


@pytest.mark.anyio
async def test_create_tables_enables_pgvector_then_creates_all(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql://user:pass@localhost:5432/db")
    engine = _FakeEngine()

    def _fake_create(url: str) -> _FakeEngine:
        engine.url = url
        return engine

    monkeypatch.setattr(db, "create_async_engine", _fake_create)

    await db.create_tables()

    assert engine.url == "postgresql+asyncpg://user:pass@localhost:5432/db"
    # The extension must exist before any vector column is created.
    assert engine.conn.sql == ["CREATE EXTENSION IF NOT EXISTS vector"]
    assert engine.conn.synced == [db.SQLModel.metadata.create_all]
    assert engine.disposed


@pytest.mark.anyio
async def test_create_tables_disposes_engine_on_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql://user:pass@localhost:5432/db")
    engine = _FakeEngine(fail=True)
    monkeypatch.setattr(db, "create_async_engine", lambda url: engine)

    with pytest.raises(ConnectionError, match="db down"):
        await db.create_tables()
    assert engine.disposed


def test_metadata_registers_every_table() -> None:
    # Importing app.db must register all models, or create_all would skip tables.
    expected = {
        "user",
        "team",
        "membership",
        "repository_reference",
        "paper",
        "project",
        "analysis_result",
        "fix_record",
        "agentsession",
        "experiment",
        "experimentrun",
        "report",
        "knowledge_base",
        "kb_node",
        "kb_edge",
    }
    assert expected <= set(db.SQLModel.metadata.tables)
