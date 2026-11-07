"""Integration tests for the current-user routes ``GET /api/me`` and
``GET /api/me/teams``.

Both resolve the acting User from the ``Authorization: Bearer`` JWT via
:func:`app.deps.get_current_user`, so the auth-rejection paths (missing token →
``401``, token for an unknown user → ``401``) are covered alongside the happy
paths. The suite runs DB-free: a small in-memory store seeds Users, Teams, and
Memberships, and a fake session serves the ``get_current_user`` user lookup and
the membership→team join the ``/me/teams`` route issues. The real SQL runs
against the Postgres service container in CI.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator

import httpx2
import pytest

from app.db import get_session
from app.main import app
from app.models import Membership, Team, User
from app.security import create_access_token
from tests.auth_helpers import auth_header, bearer, make_user
from tests.fake_session import FakeScalars, filter_rows


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


class _JoinRow:
    """A tuple-like row the ``/me/teams`` join yields: team_id, name, role."""

    def __init__(self, team_id: object, name: str, role: str) -> None:
        self.team_id = team_id
        self.name = name
        self.role = role


class _Result:
    """Minimal async-``Result`` stand-in for both query shapes the routes use.

    ``get_current_user`` reads ``.scalars().first()`` (the single-entity User
    lookup); ``/me/teams`` reads ``.all()`` (the multi-column join). This serves
    both from the same stored rows.
    """

    def __init__(self, rows: list[object]) -> None:
        self._rows = rows

    def scalars(self) -> FakeScalars:
        return FakeScalars(self._rows)

    def all(self) -> list[object]:
        return self._rows


class _Store:
    """In-memory Users, Teams, and Memberships the fake session reads."""

    def __init__(self) -> None:
        self.users: list[User] = []
        self.teams: list[Team] = []
        self.memberships: list[Membership] = []

    def rows(self, model: type) -> list[User]:
        return {User: list(self.users)}[model]


class _FakeSession:
    """A fake async session serving the user lookup and the team join.

    ``execute`` distinguishes the two statements the routes issue: the
    single-entity ``select(User).where(...)`` from ``get_current_user`` (served
    through :func:`tests.fake_session.filter_rows`), and the multi-column
    membership→team join from ``/me/teams`` (served by replaying the join in
    Python from the store, ordered by team name then id to match the SQL).
    """

    def __init__(self, store: _Store) -> None:
        self._store = store

    async def __aenter__(self) -> _FakeSession:
        return self

    async def __aexit__(self, *exc: object) -> None:
        return None

    async def execute(self, statement: object) -> _Result:
        descriptions = statement.column_descriptions  # type: ignore[attr-defined]
        if len(descriptions) == 1 and descriptions[0]["entity"] is User:
            rows = filter_rows(self._store.users, statement.whereclause)  # type: ignore[attr-defined]
            return _Result(rows)
        return _Result(list(self._join_rows(statement)))

    def _join_rows(self, statement: object) -> list[_JoinRow]:
        # Replay select(Membership.team_id, Team.name, Membership.role) joined to
        # Team and filtered to the acting user, ordered by team name then id.
        (user_id,) = (value for _, value in _equalities(statement))
        teams_by_id = {team.id: team for team in self._store.teams}
        rows: list[_JoinRow] = []
        for membership in self._store.memberships:
            if membership.user_id != user_id:
                continue
            team = teams_by_id.get(membership.team_id)
            if team is None:
                continue
            rows.append(_JoinRow(membership.team_id, team.name, membership.role))
        rows.sort(key=lambda row: (row.name, str(row.team_id)))
        return list(rows)


def _equalities(statement: object) -> list[tuple[str, object]]:
    """Return the ``(column, value)`` equalities of a statement's WHERE clause."""
    whereclause = statement.whereclause  # type: ignore[attr-defined]
    clauses = getattr(whereclause, "clauses", None)
    comparisons = clauses if clauses is not None else [whereclause]
    return [(cmp.left.key, cmp.right.value) for cmp in comparisons]


def _override_session(session: _FakeSession):
    async def _dependency() -> AsyncGenerator[_FakeSession]:
        yield session

    return _dependency


async def _get(path: str, session: _FakeSession, headers: dict[str, str]) -> httpx2.Response:
    app.dependency_overrides[get_session] = _override_session(session)
    try:
        transport = httpx2.ASGITransport(app=app)
        async with httpx2.AsyncClient(transport=transport, base_url="http://test") as client:
            return await client.get(path, headers=headers)
    finally:
        app.dependency_overrides.clear()


def _store_with_user() -> tuple[_Store, User]:
    store = _Store()
    user = make_user(name="Ada Lovelace", username="ada")
    store.users.append(user)
    return store, user


# --- GET /api/me -----------------------------------------------------------


@pytest.mark.anyio
async def test_me_returns_the_resolved_user() -> None:
    store, user = _store_with_user()
    response = await _get("/api/me", _FakeSession(store), auth_header(user))

    assert response.status_code == 200
    assert response.json() == {
        "id": str(user.id),
        "name": "Ada Lovelace",
        "username": "ada",
    }


@pytest.mark.anyio
async def test_me_rejects_missing_token() -> None:
    store, _ = _store_with_user()
    response = await _get("/api/me", _FakeSession(store), {})
    assert response.status_code == 401


@pytest.mark.anyio
async def test_me_rejects_token_for_unknown_user() -> None:
    store, _ = _store_with_user()
    # A well-signed token whose user id is not in the store resolves nobody.
    response = await _get(
        "/api/me", _FakeSession(store), bearer(create_access_token(make_user().id))
    )
    assert response.status_code == 401


# --- GET /api/me/teams -----------------------------------------------------


@pytest.mark.anyio
async def test_my_teams_lists_memberships_with_role_ordered_by_name() -> None:
    store, user = _store_with_user()
    nlp = Team(name="NLP Group")
    vision = Team(name="Vision Lab")
    other = Team(name="Someone Else's Team")
    store.teams.extend([nlp, vision, other])
    store.memberships.extend(
        [
            Membership(user_id=user.id, team_id=nlp.id, role="member"),
            Membership(user_id=user.id, team_id=vision.id, role="leader"),
            # A membership for a different user must not leak in.
            Membership(user_id=make_user(username="x").id, team_id=other.id, role="leader"),
        ]
    )

    response = await _get("/api/me/teams", _FakeSession(store), auth_header(user))

    assert response.status_code == 200
    assert response.json() == [
        {"team_id": str(nlp.id), "team_name": "NLP Group", "role": "member"},
        {"team_id": str(vision.id), "team_name": "Vision Lab", "role": "leader"},
    ]


@pytest.mark.anyio
async def test_my_teams_is_empty_for_a_user_in_no_team() -> None:
    store, user = _store_with_user()
    response = await _get("/api/me/teams", _FakeSession(store), auth_header(user))
    assert response.status_code == 200
    assert response.json() == []


@pytest.mark.anyio
async def test_my_teams_rejects_missing_token() -> None:
    store, _ = _store_with_user()
    response = await _get("/api/me/teams", _FakeSession(store), {})
    assert response.status_code == 401
