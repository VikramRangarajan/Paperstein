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
from app.pipeline import providers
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

    monkeypatch.setattr(main_module, "create_tables", _fake_create_tables)
    built = create_app()
    async with lifespan(built):
        assert calls == ["create_tables"]
        # The default KB seams are registered for the app's lifetime.
        assert isinstance(providers.get_embedding_service(), HashingEmbeddingService)
        assert isinstance(providers.get_edge_builder(), SemanticEdgeBuilder)
        # The default CPU worker pool is registered as the WorkerPool seam.
        assert isinstance(providers.get_worker_pool(), SubprocessWorkerPool)
    # ...and cleared again on shutdown.
    with pytest.raises(LookupError):
        providers.get_embedding_service()
    with pytest.raises(LookupError):
        providers.get_edge_builder()
    with pytest.raises(LookupError):
        providers.get_worker_pool()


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
