"""Integration tests for the AgentSession retrieval route.

Covers ``GET /api/sessions/{session_id}`` without a live Postgres connection.
The :func:`app.db.get_session` dependency is overridden with a fake async session
that returns canned AgentSession / Membership rows keyed by the queried entity
type, and :func:`app.deps.get_current_user` is overridden to resolve the acting
User. The member (``200``), non-member (``403``), unknown-id (``404``), and
malformed-id (``400``) paths are driven in-process through httpx2's ASGI
transport; the real SQL runs against the Postgres service container in CI.
"""

from typing import Any
from uuid import UUID, uuid4

import httpx2
import pytest
from sqlmodel.sql.expression import SelectOfScalar

from app import deps
from app.db import get_session
from app.main import app
from app.models import AgentSession, Membership, User

_TEAM_ID = UUID(int=1)
_USER_ID = UUID(int=2)
_SESSION_ID = UUID(int=3)
_PROJECT_ID = UUID(int=4)


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


class _FakeResult:
    """A minimal stand-in for a SQLAlchemy ``Result``.

    Wraps a list of canned rows and exposes the ``scalars().first()`` shape the
    route uses.
    """

    def __init__(self, rows: list[Any]) -> None:
        self._rows = rows

    def scalars(self) -> _FakeResult:
        return self

    def first(self) -> Any:
        return self._rows[0] if self._rows else None


class _FakeSession:
    """A fake async session returning canned rows keyed by queried entity.

    ``rows`` maps a SQLModel entity type to the list of rows :meth:`execute`
    returns for a ``select`` of that entity, so a single session can answer both
    the AgentSession and Membership queries the route issues.
    """

    def __init__(self, rows: dict[type, list[Any]]) -> None:
        self._rows = rows

    async def execute(self, statement: SelectOfScalar[Any]) -> _FakeResult:
        entity = statement.column_descriptions[0]["entity"]
        return _FakeResult(self._rows.get(entity, []))


def _override_session(session: _FakeSession):
    """Build a ``get_session`` override yielding the given fake session."""

    async def _dependency():
        yield session

    return _dependency


def _override_current_user():
    """Build a ``get_current_user`` override yielding the acting User."""

    async def _dependency() -> User:
        return User(id=_USER_ID, name="Ada", username="ada", password_hash="h")

    return _dependency


def _agent_session(**overrides: Any) -> AgentSession:
    """Build a canned AgentSession with sensible defaults for the tests."""
    fields: dict[str, Any] = {
        "id": _SESSION_ID,
        "project_id": _PROJECT_ID,
        "team_id": _TEAM_ID,
        "started_by_user_id": _USER_ID,
        "agent_metadata": {},
    }
    fields.update(overrides)
    return AgentSession(**fields)


async def _get_session_record(rows: dict[type, list[Any]]) -> httpx2.Response:
    """Drive ``GET /api/sessions/{session_id}`` against a canned session."""
    session = _FakeSession(rows)
    app.dependency_overrides[get_session] = _override_session(session)
    app.dependency_overrides[deps.get_current_user] = _override_current_user()
    try:
        transport = httpx2.ASGITransport(app=app)
        async with httpx2.AsyncClient(transport=transport, base_url="http://test") as client:
            return await client.get(f"/api/sessions/{_SESSION_ID}")
    finally:
        app.dependency_overrides.clear()


@pytest.mark.anyio
async def test_get_session_member_allowed() -> None:
    agent_session = _agent_session(agent_metadata={"cli": "kiro", "turns": 3})
    membership = Membership(id=uuid4(), user_id=_USER_ID, team_id=_TEAM_ID, role="member")
    response = await _get_session_record({AgentSession: [agent_session], Membership: [membership]})

    assert response.status_code == 200
    body = response.json()
    assert body["session_id"] == str(_SESSION_ID)
    assert body["project_id"] == str(_PROJECT_ID)
    assert body["team_id"] == str(_TEAM_ID)
    assert body["started_by_user_id"] == str(_USER_ID)
    assert body["started_at"] is not None
    assert body["agent_metadata"] == {"cli": "kiro", "turns": 3}


@pytest.mark.anyio
async def test_get_session_non_member_returns_403() -> None:
    agent_session = _agent_session()
    response = await _get_session_record({AgentSession: [agent_session], Membership: []})

    assert response.status_code == 403
    assert response.json()["detail"] == "Not a member of this session's team"


@pytest.mark.anyio
async def test_get_session_unknown_id_returns_404() -> None:
    response = await _get_session_record({AgentSession: []})

    assert response.status_code == 404
    assert response.json()["detail"] == "Session not found"


@pytest.mark.anyio
async def test_get_session_malformed_id_returns_400() -> None:
    app.dependency_overrides[deps.get_current_user] = _override_current_user()
    app.dependency_overrides[get_session] = _override_session(_FakeSession({}))
    try:
        transport = httpx2.ASGITransport(app=app)
        async with httpx2.AsyncClient(transport=transport, base_url="http://test") as client:
            response = await client.get("/api/sessions/not-a-uuid")
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 400
    assert response.json()["detail"] == "Malformed session identifier"
