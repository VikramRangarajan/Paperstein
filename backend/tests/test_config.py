"""Tests for ``PAPERSTEIN_SUBMISSIONS_ENABLED``, ``GET /api/config`` and the submit gate."""

from typing import Any

import httpx2
import pytest
from fastapi import FastAPI

from app import deps
from app import main as main_module
from app.db import get_session
from app.main import app, lifespan
from app.routes import projects
from app.routes.config import (
    SUBMISSIONS_DISABLED_MESSAGE,
    SUBMISSIONS_ENABLED_ENV,
    submissions_enabled,
)
from tests.test_projects import (
    _TEAM_ID,
    _FakeSession,
    _kb_seams,  # noqa: F401 - re-exported so the shared KB-seam fixture applies here
    _override_membership,
    _override_session,
)


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


def test_message_is_the_agreed_copy() -> None:
    assert SUBMISSIONS_DISABLED_MESSAGE == (
        "New reproductions can't run on this hosted demo. The Kiro agent needs more memory and "
        "disk than the free tier provides, so this site only shows finished reproductions. "
        "Browse them on Home."
    )


def test_default_is_enabled_when_unset(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(SUBMISSIONS_ENABLED_ENV, raising=False)
    assert submissions_enabled() is True


@pytest.mark.parametrize("raw", ["", "  ", "1", "true", "YES", " True "])
def test_enabled_values(monkeypatch: pytest.MonkeyPatch, raw: str) -> None:
    monkeypatch.setenv(SUBMISSIONS_ENABLED_ENV, raw)
    assert submissions_enabled() is True


@pytest.mark.parametrize("raw", ["0", "false", "NO", " False "])
def test_disabled_values(monkeypatch: pytest.MonkeyPatch, raw: str) -> None:
    monkeypatch.setenv(SUBMISSIONS_ENABLED_ENV, raw)
    assert submissions_enabled() is False


def test_unknown_value_fails_fast(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(SUBMISSIONS_ENABLED_ENV, "maybe")
    with pytest.raises(RuntimeError, match=SUBMISSIONS_ENABLED_ENV):
        submissions_enabled()


@pytest.mark.anyio
async def test_lifespan_rejects_unknown_value(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql://u:p@localhost:5432/d")
    monkeypatch.setenv("JWT_SECRET", "x" * 32)
    monkeypatch.setenv(SUBMISSIONS_ENABLED_ENV, "maybe")

    async def _must_not_run() -> None:
        raise AssertionError("create_tables ran with an invalid setting")

    monkeypatch.setattr(main_module, "create_tables", _must_not_run)
    with pytest.raises(RuntimeError, match=SUBMISSIONS_ENABLED_ENV):
        async with lifespan(FastAPI(lifespan=lifespan)):
            pass


async def _get_config() -> httpx2.Response:
    transport = httpx2.ASGITransport(app=app)
    async with httpx2.AsyncClient(transport=transport, base_url="http://test") as client:
        return await client.get("/api/config")


@pytest.mark.anyio
async def test_config_enabled(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(SUBMISSIONS_ENABLED_ENV, raising=False)
    response = await _get_config()
    assert response.status_code == 200
    assert response.json() == {"submissions_enabled": True, "submissions_disabled_reason": None}


@pytest.mark.anyio
async def test_config_disabled(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(SUBMISSIONS_ENABLED_ENV, "false")
    response = await _get_config()
    assert response.status_code == 200
    assert response.json() == {
        "submissions_enabled": False,
        "submissions_disabled_reason": SUBMISSIONS_DISABLED_MESSAGE,
    }


async def _submit(session: _FakeSession) -> httpx2.Response:
    app.dependency_overrides[get_session] = _override_session(session)
    app.dependency_overrides[deps.require_team_member] = _override_membership()
    try:
        transport = httpx2.ASGITransport(app=app)
        async with httpx2.AsyncClient(transport=transport, base_url="http://test") as client:
            return await client.post(
                f"/api/teams/{_TEAM_ID}/projects",
                json={"name": "P", "source_ref": "arxiv:1234.5678"},
            )
    finally:
        app.dependency_overrides.clear()


@pytest.mark.anyio
async def test_submit_refused_when_disabled_and_creates_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(SUBMISSIONS_ENABLED_ENV, "false")
    launched: list[Any] = []
    monkeypatch.setattr(projects, "launch_pipeline", lambda *a, **k: launched.append(a))
    session = _FakeSession()
    response = await _submit(session)
    assert response.status_code == 503
    assert response.json() == {"detail": SUBMISSIONS_DISABLED_MESSAGE}
    assert session.added == []
    assert session.committed is False
    assert launched == []


@pytest.mark.anyio
async def test_submit_allowed_when_enabled(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(SUBMISSIONS_ENABLED_ENV, "true")
    monkeypatch.setattr(projects, "launch_pipeline", lambda *a, **k: None)
    session = _FakeSession()
    response = await _submit(session)
    assert response.status_code == 201
    assert session.committed is True
