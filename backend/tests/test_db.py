"""Unit tests for ``app.db``: ``DATABASE_URL`` validation, engine/session
construction, the pgvector registration hook, and the ``get_session``
dependency.

These tests never open a live Postgres connection. ``create_async_engine``
constructs the engine lazily, and the connection-dependent paths (the pgvector
``connect`` hook and the ``get_session`` async generator) are exercised with
fakes/monkeypatching so the suite reaches 100% coverage without a database.
"""

from uuid import UUID

import pytest
from sqlalchemy.dialects import postgresql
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


def test_create_engine_adds_no_connect_hook(monkeypatch: pytest.MonkeyPatch) -> None:
    # Regression: an asyncpg pgvector codec registered on connect rejected the
    # text the SQLAlchemy Vector type already produces, so every KB_Node insert
    # failed. The app engine must carry exactly the listeners of a bare engine.
    monkeypatch.setenv("DATABASE_URL", "postgresql://user:pass@localhost:5432/db")
    bare = create_async_engine(db._async_url(db.get_database_url()))
    engine = db.create_engine()
    assert len(engine.sync_engine.pool.dispatch.connect) == len(
        bare.sync_engine.pool.dispatch.connect
    )


def test_vector_column_encodes_to_text_without_a_codec() -> None:
    # Why no codec is needed: the column type itself turns a list into the
    # pgvector text literal before asyncpg sees it.
    column_type = db.SQLModel.metadata.tables["kb_node"].c.embedding.type
    process = column_type.bind_processor(postgresql.asyncpg.dialect())
    assert process is not None
    assert process([1.0, 2.5]) == "[1.0,2.5]"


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

    def __init__(self, missing: list[str] | None = None) -> None:
        self.sql: list[str] = []
        self.synced: list[object] = []
        self.missing = missing or []

    async def execute(self, statement: object) -> None:
        self.sql.append(str(statement))

    async def run_sync(self, fn: object) -> list[str] | None:
        self.synced.append(fn)
        # Only the schema check returns a value: the columns it found missing.
        return self.missing if fn is db.find_missing_columns else None


class _FakeBegin:
    def __init__(self, conn: _FakeConn) -> None:
        self.conn = conn

    async def __aenter__(self) -> _FakeConn:
        return self.conn

    async def __aexit__(self, *exc: object) -> None:
        return None


class _FakeEngine:
    def __init__(self, fail: bool = False, missing: list[str] | None = None) -> None:
        self.conn = _FakeConn(missing)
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
    # Tables are created first, then the live schema is compared with the models.
    assert engine.conn.synced == [db.SQLModel.metadata.create_all, db.find_missing_columns]
    assert engine.disposed


@pytest.mark.anyio
async def test_create_tables_rejects_a_stale_schema(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql://user:pass@localhost:5432/db")
    engine = _FakeEngine(missing=["project.activity", "experimentrun.run_spec"])
    monkeypatch.setattr(db, "create_async_engine", lambda url: engine)

    with pytest.raises(RuntimeError, match=r"project\.activity, experimentrun\.run_spec") as info:
        await db.create_tables()

    # The message names the remedy, and the engine is still disposed.
    assert "ALTER TABLE" in str(info.value)
    assert "docker compose down -v" in str(info.value)
    assert engine.disposed


class _FakeInspector:
    """Reports a fixed set of column names for every table, minus those dropped."""

    def __init__(self, dropped: set[tuple[str, str]]) -> None:
        self.dropped = dropped

    def get_columns(self, table_name: str) -> list[dict[str, str]]:
        table = db.SQLModel.metadata.tables[table_name]
        return [
            {"name": column.name}
            for column in table.columns
            if (table_name, column.name) not in self.dropped
        ]


def test_find_missing_columns_reports_nothing_when_schema_matches(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(db, "inspect", lambda conn: _FakeInspector(set()))

    assert db.find_missing_columns(object()) == []  # type: ignore[arg-type]


def test_find_missing_columns_names_each_absent_column(monkeypatch: pytest.MonkeyPatch) -> None:
    dropped = {("project", "activity"), ("experimentrun", "run_spec")}
    monkeypatch.setattr(db, "inspect", lambda conn: _FakeInspector(dropped))

    assert sorted(db.find_missing_columns(object())) == [  # type: ignore[arg-type]
        "experimentrun.run_spec",
        "project.activity",
    ]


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


def test_engine_json_serializer_writes_uuids_as_strings(monkeypatch: pytest.MonkeyPatch) -> None:
    # Regression: Report.reproduced is list[UUID] in a JSONB column, and the
    # default json.dumps raised TypeError, so a completed run's Report failed.
    monkeypatch.setenv("DATABASE_URL", "postgresql://user:pass@localhost:5432/db")
    engine = db.create_engine()
    assert engine.sync_engine.dialect._json_serializer is db._json_serializer
    run_id = UUID("12345678-1234-5678-1234-567812345678")
    assert db._json_serializer({"reproduced": [run_id], "n": 1}) == (
        '{"reproduced": ["12345678-1234-5678-1234-567812345678"], "n": 1}'
    )


def test_json_serializer_still_rejects_unknown_types() -> None:
    with pytest.raises(TypeError, match="Object of type object is not JSON serializable"):
        db._json_serializer({"bad": object()})


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("postgresql://u:p@db:5432/x", "postgresql+asyncpg://u:p@db:5432/x"),
        (
            "postgresql://u:p@ep-x.neon.tech/x?sslmode=require&channel_binding=require",
            "postgresql+asyncpg://u:p@ep-x.neon.tech/x?ssl=require",
        ),
    ],
)
def test_async_url_maps_libpq_ssl_options(url: str, expected: str) -> None:
    # asyncpg rejects libpq's sslmode/channel_binding, which hosted Postgres URLs carry.
    assert db._async_url(url) == expected


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("postgresql://u:p@ep-x-pooler.c-9.us-east-2.aws.neon.tech/x", {"statement_cache_size": 0}),
        ("postgresql://u:p@ep-x.c-9.us-east-2.aws.neon.tech/x", {}),
        ("postgresql://u:p@localhost:5432/x", {}),
    ],
)
def test_connect_args_disable_statement_cache_only_for_neon_pooler(
    url: str, expected: dict[str, object]
) -> None:
    # PgBouncer in transaction mode cannot keep asyncpg's prepared statements.
    assert db._connect_args(url) == expected
