"""Unit tests for ``app.db``: ``DATABASE_URL`` validation, engine/session
construction, the pgvector registration hook, and the ``get_session``
dependency.

These tests never open a live Postgres connection. ``create_async_engine``
constructs the engine lazily, and the connection-dependent paths (the pgvector
``connect`` hook and the ``get_session`` async generator) are exercised with
fakes/monkeypatching so the suite reaches 100% coverage without a database.
"""

import pytest

from app import db


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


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


class _FakeDBAPIConnection:
    """Records the callable passed to ``run_async`` without connecting."""

    def __init__(self) -> None:
        self.ran: object | None = None

    def run_async(self, fn: object) -> None:
        self.ran = fn


def test_register_pgvector_hook_fires_on_connect(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql://user:pass@localhost:5432/db")
    engine = db.create_engine()

    fake_conn = _FakeDBAPIConnection()
    # Run the pgvector "connect" listener that create_engine wired up, against
    # our fake connection, so the hook is exercised without a live connection.
    listener = next(
        fn for fn in engine.sync_engine.pool.dispatch.connect if fn.__name__ == "_on_connect"
    )
    listener(fake_conn, object())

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

    monkeypatch.setattr(db, "create_engine", lambda: object())
    monkeypatch.setattr(db, "create_session_factory", lambda engine: lambda: fake_session)

    agen = db.get_session()
    yielded = await agen.__anext__()
    assert yielded is fake_session
    assert fake_session.closed is False

    with pytest.raises(StopAsyncIteration):
        await agen.__anext__()
    assert fake_session.closed is True
