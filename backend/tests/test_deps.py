"""Unit tests for ``app.deps``: current-user resolution and team guards.

These tests never open a live Postgres connection. The dependency functions are
driven directly with a small fake async session whose ``exec`` returns a canned
result (a seeded ``User``/``Membership`` row, or ``None`` for "no match"), so
both the happy paths and the ``401``/``403`` error branches are exercised to
100% coverage without a database. The real wiring against Postgres is covered by
the route integration tests in CI.
"""

from typing import Any
from uuid import UUID

import pytest
from fastapi import HTTPException

from app import deps
from app.models import Membership, User


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


class _FakeScalarResult:
    """Stand-in for ``Result.scalars()``: yields the single canned row."""

    def __init__(self, row: object | None) -> None:
        self._row = row

    def first(self) -> object | None:
        return self._row


class _FakeResult:
    """A stand-in for the result of ``session.execute``: returns a canned row."""

    def __init__(self, row: object | None) -> None:
        self._row = row

    def scalars(self) -> _FakeScalarResult:
        return _FakeScalarResult(self._row)


class _FakeSession:
    """A fake async session recording the statement passed to ``execute``.

    ``execute`` returns the queued ``_FakeResult`` regardless of the statement,
    so the dependency logic is exercised without touching a database.
    """

    def __init__(self, row: object | None) -> None:
        self._row = row
        self.statements: list[Any] = []

    async def execute(self, statement: Any) -> _FakeResult:
        self.statements.append(statement)
        return _FakeResult(self._row)


def _user() -> User:
    return User(name="Ada", auth_reference="auth-ref-123")


@pytest.mark.anyio
async def test_get_current_user_resolves_seeded_user() -> None:
    user = _user()
    session = _FakeSession(user)

    resolved = await deps.get_current_user(
        auth_reference="auth-ref-123",
        session=session,  # type: ignore[arg-type]
    )

    assert resolved is user
    # The lookup was driven through the session exactly once.
    assert len(session.statements) == 1


@pytest.mark.anyio
async def test_get_current_user_unknown_reference_raises_401() -> None:
    session = _FakeSession(None)

    with pytest.raises(HTTPException) as excinfo:
        await deps.get_current_user(
            auth_reference="missing",
            session=session,  # type: ignore[arg-type]
        )

    assert excinfo.value.status_code == 401
    assert excinfo.value.detail == "Unknown auth reference"


@pytest.mark.anyio
@pytest.mark.parametrize("blank", ["", "   ", "\t\n"])
async def test_get_current_user_blank_reference_raises_401(blank: str) -> None:
    # A present-but-blank header must never resolve a User: the guard rejects it
    # with a 401 before any lookup runs, so the session is never queried even
    # though it holds a seeded User.
    session = _FakeSession(_user())

    with pytest.raises(HTTPException) as excinfo:
        await deps.get_current_user(
            auth_reference=blank,
            session=session,  # type: ignore[arg-type]
        )

    assert excinfo.value.status_code == 401
    assert excinfo.value.detail == "Unknown auth reference"
    # The blank reference short-circuits before the DB lookup.
    assert session.statements == []


@pytest.mark.anyio
async def test_require_team_member_allows_member() -> None:
    user = _user()
    team_id = UUID(int=1)
    membership = Membership(user_id=user.id, team_id=team_id, role="member")
    session = _FakeSession(membership)

    resolved = await deps.require_team_member(
        team_id=team_id,
        user=user,
        session=session,  # type: ignore[arg-type]
    )

    assert resolved is membership


@pytest.mark.anyio
async def test_require_team_member_rejects_non_member_403() -> None:
    user = _user()
    session = _FakeSession(None)

    with pytest.raises(HTTPException) as excinfo:
        await deps.require_team_member(
            team_id=UUID(int=1),
            user=user,
            session=session,  # type: ignore[arg-type]
        )

    assert excinfo.value.status_code == 403
    assert excinfo.value.detail == "Not a member of this team"


@pytest.mark.anyio
async def test_require_team_leader_allows_leader() -> None:
    membership = Membership(user_id=UUID(int=2), team_id=UUID(int=1), role="leader")

    resolved = await deps.require_team_leader(membership=membership)

    assert resolved is membership


@pytest.mark.anyio
async def test_require_team_leader_rejects_non_leader_403() -> None:
    membership = Membership(user_id=UUID(int=2), team_id=UUID(int=1), role="member")

    with pytest.raises(HTTPException) as excinfo:
        await deps.require_team_leader(membership=membership)

    assert excinfo.value.status_code == 403
    assert excinfo.value.detail == "Team leader role required"
