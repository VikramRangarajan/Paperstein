"""Integration tests for the ``/api/health`` route and the ``/api/*`` surface.

These tests never open a live Postgres connection. The :func:`app.db.get_session`
dependency is overridden with a fake async session whose ``execute`` either
returns a canned result (the reachable ``200`` path) or raises a connection
error (the unreachable ``503`` path), and the app is driven in-process through
httpx2's ASGI transport. The lifespan ``DATABASE_URL`` validation is exercised
by building the app with the env set vs unset, again without connecting. The
real DB-reachable path is covered against the Postgres service container in CI.
"""

from typing import Any

import httpx2
import pytest
from fastapi import FastAPI

from app import main as main_module
from app.db import get_session
from app.embeddings import HashingEmbeddingService, SemanticEdgeBuilder
from app.main import app, create_app, lifespan
from app.models import Project
from app.pipeline import providers
from app.pipeline.agent_runner import KiroCliAgentRunner
from app.pipeline.cpu_worker import SubprocessWorkerPool


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


class _FakeSession:
    """A fake async session whose ``execute`` succeeds or raises.

    When ``error`` is set, ``execute`` raises it to simulate an unreachable
    Database; otherwise it records the statement and returns a sentinel, so the
    reachable and unreachable branches are both driven without a database.
    """

    def __init__(self, error: Exception | None = None) -> None:
        self._error = error
        self.statements: list[Any] = []

    async def execute(self, statement: Any) -> object:
        self.statements.append(statement)
        if self._error is not None:
            raise self._error
        return object()


def _override_session(session: _FakeSession):
    """Build a ``get_session`` override yielding the given fake session."""

    async def _dependency():
        yield session

    return _dependency


@pytest.mark.anyio
async def test_health_returns_200_when_db_reachable() -> None:
    session = _FakeSession()
    app.dependency_overrides[get_session] = _override_session(session)
    try:
        transport = httpx2.ASGITransport(app=app)
        async with httpx2.AsyncClient(transport=transport, base_url="http://test") as client:
            response = await client.get("/api/health")
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}
    # The probe drove exactly one SELECT 1 through the session.
    assert len(session.statements) == 1


@pytest.mark.anyio
async def test_health_returns_503_when_db_unreachable() -> None:
    session = _FakeSession(error=ConnectionError("cannot reach database"))
    app.dependency_overrides[get_session] = _override_session(session)
    try:
        transport = httpx2.ASGITransport(app=app)
        async with httpx2.AsyncClient(transport=transport, base_url="http://test") as client:
            response = await client.get("/api/health")
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 503
    assert response.json()["detail"] == "Database connection is not reachable"


@pytest.mark.anyio
async def test_openapi_schema_covers_api_health() -> None:
    transport = httpx2.ASGITransport(app=app)
    async with httpx2.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get("/openapi.json")

    assert response.status_code == 200
    schema = response.json()
    # Every application endpoint lives under /api/* (Req 7.1, 7.3).
    assert "/api/health" in schema["paths"]
    assert "get" in schema["paths"]["/api/health"]
    assert all(path.startswith("/api/") for path in schema["paths"])


@pytest.mark.anyio
async def test_unknown_api_path_returns_404() -> None:
    transport = httpx2.ASGITransport(app=app)
    async with httpx2.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get("/api/does-not-exist")

    assert response.status_code == 404


@pytest.mark.anyio
async def test_lifespan_validates_database_url(monkeypatch: pytest.MonkeyPatch) -> None:
    # A valid Postgres URL lets startup complete and creates the tables. The
    # table creation is stubbed so no connection is opened.
    monkeypatch.setenv("DATABASE_URL", "postgresql://user:pass@localhost:5432/db")
    calls: list[str] = []

    async def _fake_create_tables() -> None:
        calls.append("create_tables")

    async def _fake_recover() -> None:
        calls.append("recover")

    monkeypatch.setattr(main_module, "create_tables", _fake_create_tables)
    monkeypatch.setattr(main_module, "_recover_interrupted_work", _fake_recover)
    built = create_app()
    async with lifespan(built):
        # Tables are created first, then interrupted work is recovered.
        assert calls == ["create_tables", "recover"]
        # The default KB seams are registered for the app's lifetime.
        assert isinstance(providers.get_embedding_service(), HashingEmbeddingService)
        assert isinstance(providers.get_edge_builder(), SemanticEdgeBuilder)
        # The default CPU worker pool is registered as the WorkerPool seam.
        assert isinstance(providers.get_worker_pool(), SubprocessWorkerPool)
        # The real headless agent runner is registered as the AgentRunner seam.
        assert isinstance(providers.get_agent_runner(), KiroCliAgentRunner)
    # ...and cleared again on shutdown.
    with pytest.raises(LookupError):
        providers.get_embedding_service()
    with pytest.raises(LookupError):
        providers.get_edge_builder()
    with pytest.raises(LookupError):
        providers.get_worker_pool()
    with pytest.raises(LookupError):
        providers.get_agent_runner()


@pytest.mark.anyio
async def test_lifespan_rejects_missing_database_url(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DATABASE_URL", raising=False)

    async def _must_not_run() -> None:
        raise AssertionError("create_tables ran without a valid DATABASE_URL")

    monkeypatch.setattr(main_module, "create_tables", _must_not_run)
    built = FastAPI(lifespan=lifespan)
    with pytest.raises(RuntimeError, match="DATABASE_URL required"):
        async with lifespan(built):
            pass


@pytest.mark.anyio
async def test_lifespan_refuses_parallel_runs_without_skypilot(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql://u:p@localhost:5432/d")
    monkeypatch.setenv("JWT_SECRET", "x" * 32)
    monkeypatch.setenv(main_module.PARALLEL_RUNS_ENV, "2")
    monkeypatch.delenv("WORKER_BACKEND", raising=False)

    async def _must_not_run() -> None:
        raise AssertionError("create_tables ran with an invalid PARALLEL_RUNS")

    monkeypatch.setattr(main_module, "create_tables", _must_not_run)
    built = FastAPI(lifespan=lifespan)
    with pytest.raises(RuntimeError, match="requires WORKER_BACKEND=skypilot"):
        async with lifespan(built):
            pass


@pytest.mark.anyio
async def test_record_transcript_path_persists_on_the_project(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The real runner's transcript-path callback stores the path on the Project."""
    from uuid import uuid4

    from tests.e2e_support import FakeSessionFactory, Store

    store = Store()
    project = Project(name="demo", team_id=uuid4(), paper_id=uuid4(), created_by_user_id=uuid4())
    store.projects[project.id] = project
    factory = FakeSessionFactory(store)
    monkeypatch.setattr(main_module.db, "get_session_factory", lambda: factory)

    from pathlib import Path

    await main_module._record_transcript_path(project.id, Path("/data/transcripts/x.md"))
    assert store.projects[project.id].transcript_path == "/data/transcripts/x.md"


@pytest.mark.anyio
async def test_record_transcript_path_is_a_noop_for_unknown_project(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A transcript-path callback for a vanished Project is a safe no-op."""
    from pathlib import Path
    from uuid import uuid4

    from tests.e2e_support import FakeSessionFactory, Store

    store = Store()
    factory = FakeSessionFactory(store)
    monkeypatch.setattr(main_module.db, "get_session_factory", lambda: factory)

    # No row for this id: the callback resolves nothing and returns without error.
    await main_module._record_transcript_path(uuid4(), Path("/data/transcripts/x.md"))
    assert store.projects == {}


# --- WORKER_BACKEND selector ------------------------------------------------


def test_build_worker_pool_defaults_to_subprocess(monkeypatch: pytest.MonkeyPatch) -> None:
    # Unset WORKER_BACKEND selects the local CPU subprocess pool (the default,
    # so CI and local CPU dev are unaffected).
    monkeypatch.delenv("WORKER_BACKEND", raising=False)
    assert isinstance(main_module.build_worker_pool(), SubprocessWorkerPool)


def test_build_worker_pool_subprocess_explicit(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("WORKER_BACKEND", "subprocess")
    assert isinstance(main_module.build_worker_pool(), SubprocessWorkerPool)


def test_build_worker_pool_skypilot(monkeypatch: pytest.MonkeyPatch) -> None:
    # Opting in selects the remote SkyPilot pool; it reads its target from env
    # but touches no cluster at construction.
    from app.pipeline.skypilot_worker import SkyPilotWorkerPool

    monkeypatch.setenv("WORKER_BACKEND", "skypilot")
    monkeypatch.setenv("SKYPILOT_CLUSTER_NAME", "slurm-login")
    pool = main_module.build_worker_pool()
    assert isinstance(pool, SkyPilotWorkerPool)
    assert pool.config.cluster_name == "slurm-login"


def test_build_worker_pool_passes_env_envelope_to_subprocess(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("WORKER_BACKEND", "subprocess")
    monkeypatch.setenv("PAPERSTEIN_RUN_CPUS", "4")
    monkeypatch.setenv("PAPERSTEIN_RUN_MEMORY_MB", "16384")
    monkeypatch.setenv("PAPERSTEIN_RUN_WALLCLOCK_SECONDS", "7200")
    pool = main_module.build_worker_pool()
    assert isinstance(pool, SubprocessWorkerPool)
    assert (pool.envelope.cpus, pool.envelope.memory_mb, pool.envelope.wallclock_seconds) == (
        4,
        16384,
        7200,
    )


def test_build_worker_pool_passes_env_envelope_to_skypilot(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.pipeline.skypilot_worker import SkyPilotWorkerPool

    monkeypatch.setenv("WORKER_BACKEND", "skypilot")
    monkeypatch.setenv("PAPERSTEIN_RUN_CPUS", "4")
    pool = main_module.build_worker_pool()
    assert isinstance(pool, SkyPilotWorkerPool)
    assert pool.envelope.cpus == 4


def test_build_worker_pool_invalid_envelope_fails_fast(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("WORKER_BACKEND", "subprocess")
    monkeypatch.setenv("PAPERSTEIN_RUN_CPUS", "0")
    with pytest.raises(ValueError, match="PAPERSTEIN_RUN_CPUS"):
        main_module.build_worker_pool()


def test_build_worker_pool_unknown_value_fails_fast(monkeypatch: pytest.MonkeyPatch) -> None:
    # An unknown WORKER_BACKEND fails fast with a clear error (consistent with
    # get_database_url / get_jwt_secret), never a silent fallback.
    monkeypatch.setenv("WORKER_BACKEND", "nonsense")
    with pytest.raises(RuntimeError, match="Unknown WORKER_BACKEND='nonsense'"):
        main_module.build_worker_pool()


@pytest.mark.parametrize(("raw", "expected"), [("", 1), ("1", 1), ("3", 3)])
def test_parallel_runs_reads_the_env(
    monkeypatch: pytest.MonkeyPatch, raw: str, expected: int
) -> None:
    monkeypatch.setenv(main_module.PARALLEL_RUNS_ENV, raw)
    monkeypatch.setenv("WORKER_BACKEND", "skypilot")
    assert main_module.parallel_runs() == expected


@pytest.mark.parametrize("backend", [None, "subprocess", "nonsense"])
def test_parallel_runs_above_one_requires_skypilot(
    monkeypatch: pytest.MonkeyPatch, backend: str | None
) -> None:
    monkeypatch.setenv(main_module.PARALLEL_RUNS_ENV, "2")
    if backend is None:
        monkeypatch.delenv("WORKER_BACKEND", raising=False)
    else:
        monkeypatch.setenv("WORKER_BACKEND", backend)
    with pytest.raises(RuntimeError, match="requires WORKER_BACKEND=skypilot"):
        main_module.parallel_runs()


def test_parallel_runs_one_is_fine_without_skypilot(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(main_module.PARALLEL_RUNS_ENV, "1")
    monkeypatch.delenv("WORKER_BACKEND", raising=False)
    assert main_module.parallel_runs() == 1


@pytest.mark.parametrize("raw", ["0", "two", "-1"])
def test_parallel_runs_rejects_bad_values(monkeypatch: pytest.MonkeyPatch, raw: str) -> None:
    monkeypatch.setenv(main_module.PARALLEL_RUNS_ENV, raw)
    with pytest.raises(ValueError, match="positive integer"):
        main_module.parallel_runs()
