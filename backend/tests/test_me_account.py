"""Integration tests for the account self-service routes on ``/api/me``.

Covers ``GET /api/me/projects``, ``PATCH /api/me`` (display name),
``PUT /api/me/password`` (change password), and ``DELETE /api/me`` (self-delete,
refused while leading a team). DB-free: an in-memory store holds Users,
Memberships, and Projects, and a fake session serves the single-equality
``select`` queries these routes issue plus ``add``/``delete``/``commit``.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator
from typing import Any

import httpx2
import pytest

from app.db import get_session
from app.main import app
from app.models import Membership, Project, User
from app.security import hash_password, verify_password
from tests.auth_helpers import auth_header
from tests.fake_session import FakeResult, filter_rows


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


class _Store:
    def __init__(self) -> None:
        self.users: dict[Any, User] = {}
        self.memberships: list[Membership] = []
        self.projects: list[Project] = []

    def rows(self, model: type) -> list[object]:
        tables: dict[type, list[object]] = {
            User: list(self.users.values()),
            Membership: list(self.memberships),
            Project: list(self.projects),
        }
        return tables[model]


class _FakeSession:
    """Serves the account routes' queries, mutations, and deletes.

    ``execute`` handles single-entity ``select`` with an equality-AND WHERE
    (including the ``team_id IN (...)`` project query, special-cased) via
    :func:`filter_rows`. ``delete`` removes a user or membership so the
    self-delete path is observable.
    """

    def __init__(self, store: _Store, commit_error: Exception | None = None) -> None:
        self._store = store
        self._commit_error = commit_error
        self.rolled_back = False

    async def __aenter__(self) -> _FakeSession:
        return self

    async def __aexit__(self, *exc: object) -> None:
        return None

    async def execute(self, statement: Any) -> FakeResult:
        description = statement.column_descriptions[0]
        entity = description["entity"]
        rows = self._store.rows(entity)
        where = statement.whereclause
        # The project query uses `team_id IN (...)`, which filter_rows can't do.
        if entity is Project:
            team_ids = _in_values(where)
            return FakeResult([p for p in rows if isinstance(p, Project) and p.team_id in team_ids])
        rows = filter_rows(rows, where)
        # A column select like `select(Membership.team_id)` projects one column;
        # return those scalar values rather than the whole row.
        if entity is Membership and description.get("name") == "team_id":
            return FakeResult([m.team_id for m in rows if isinstance(m, Membership)])
        return FakeResult(rows)

    def add(self, obj: object) -> None:
        if isinstance(obj, User):
            self._store.users[obj.id] = obj

    async def delete(self, obj: object) -> None:
        if isinstance(obj, User):
            self._store.users.pop(obj.id, None)
        elif isinstance(obj, Membership) and obj in self._store.memberships:
            self._store.memberships.remove(obj)

    async def commit(self) -> None:
        if self._commit_error is not None:
            raise self._commit_error

    async def rollback(self) -> None:
        self.rolled_back = True


def _in_values(whereclause: object) -> list[object]:
    """Extract the right-hand values of a single ``col.in_([...])`` clause.

    For an expanding IN, SQLAlchemy stores the list on the right-hand
    ``BindParameter``'s ``value``.
    """
    return list(whereclause.right.value)  # type: ignore[attr-defined]


def _override_session(session: _FakeSession):
    async def _dependency() -> AsyncGenerator[_FakeSession]:
        yield session

    return _dependency


async def _request(
    method: str, path: str, session: _FakeSession, headers: dict[str, str], json: object = None
) -> httpx2.Response:
    app.dependency_overrides[get_session] = _override_session(session)
    try:
        transport = httpx2.ASGITransport(app=app)
        async with httpx2.AsyncClient(transport=transport, base_url="http://test") as client:
            return await client.request(method, path, headers=headers, json=json)
    finally:
        app.dependency_overrides.clear()


def _store_with_user(password: str = "test-password") -> tuple[_Store, User]:
    store = _Store()
    user = User(name="Ada", username="ada", password_hash=hash_password(password))
    store.users[user.id] = user
    return store, user


# --- GET /api/me/projects --------------------------------------------------


@pytest.mark.anyio
async def test_my_projects_lists_projects_of_the_users_teams() -> None:
    store, user = _store_with_user()
    from uuid import uuid4

    team_a, team_b, other_team = uuid4(), uuid4(), uuid4()
    store.memberships.extend(
        [
            Membership(user_id=user.id, team_id=team_a, role="leader"),
            Membership(user_id=user.id, team_id=team_b, role="member"),
        ]
    )
    store.projects.extend(
        [
            Project(name="A1", team_id=team_a, paper_id=uuid4(), created_by_user_id=user.id),
            Project(name="B1", team_id=team_b, paper_id=uuid4(), created_by_user_id=uuid4()),
            # A project in a team the user is not in must not appear.
            Project(name="X", team_id=other_team, paper_id=uuid4(), created_by_user_id=uuid4()),
        ]
    )

    response = await _request("GET", "/api/me/projects", _FakeSession(store), auth_header(user))

    assert response.status_code == 200
    names = {item["name"] for item in response.json()}
    assert names == {"A1", "B1"}


@pytest.mark.anyio
async def test_my_projects_empty_when_in_no_team() -> None:
    store, user = _store_with_user()
    response = await _request("GET", "/api/me/projects", _FakeSession(store), auth_header(user))
    assert response.status_code == 200
    assert response.json() == []


# --- PATCH /api/me ---------------------------------------------------------


@pytest.mark.anyio
async def test_update_profile_changes_the_display_name() -> None:
    store, user = _store_with_user()
    response = await _request(
        "PATCH", "/api/me", _FakeSession(store), auth_header(user), {"name": "Ada Lovelace"}
    )
    assert response.status_code == 200
    assert response.json() == {"id": str(user.id), "name": "Ada Lovelace", "username": "ada"}
    assert store.users[user.id].name == "Ada Lovelace"


@pytest.mark.anyio
async def test_update_profile_rejects_a_blank_name() -> None:
    store, user = _store_with_user()
    response = await _request(
        "PATCH", "/api/me", _FakeSession(store), auth_header(user), {"name": ""}
    )
    assert response.status_code == 422


# --- PUT /api/me/password --------------------------------------------------


@pytest.mark.anyio
async def test_change_password_with_correct_current_password() -> None:
    store, user = _store_with_user(password="old-password")
    response = await _request(
        "PUT",
        "/api/me/password",
        _FakeSession(store),
        auth_header(user),
        {"current_password": "old-password", "new_password": "a-new-password"},
    )
    assert response.status_code == 204
    # The stored hash now verifies the new password, not the old one.
    assert verify_password("a-new-password", store.users[user.id].password_hash)
    assert not verify_password("old-password", store.users[user.id].password_hash)


@pytest.mark.anyio
async def test_change_password_rejects_a_wrong_current_password() -> None:
    store, user = _store_with_user(password="old-password")
    response = await _request(
        "PUT",
        "/api/me/password",
        _FakeSession(store),
        auth_header(user),
        {"current_password": "not-it", "new_password": "a-new-password"},
    )
    assert response.status_code == 403
    assert verify_password("old-password", store.users[user.id].password_hash)


@pytest.mark.anyio
async def test_change_password_rejects_a_short_new_password() -> None:
    store, user = _store_with_user(password="old-password")
    response = await _request(
        "PUT",
        "/api/me/password",
        _FakeSession(store),
        auth_header(user),
        {"current_password": "old-password", "new_password": "short"},
    )
    assert response.status_code == 422


# --- DELETE /api/me --------------------------------------------------------


@pytest.mark.anyio
async def test_delete_account_removes_the_user_and_memberships() -> None:
    from uuid import uuid4

    store, user = _store_with_user()
    store.memberships.append(Membership(user_id=user.id, team_id=uuid4(), role="member"))

    response = await _request("DELETE", "/api/me", _FakeSession(store), auth_header(user))

    assert response.status_code == 204
    assert user.id not in store.users
    assert store.memberships == []


@pytest.mark.anyio
async def test_delete_account_refused_while_leading_a_team() -> None:
    from uuid import uuid4

    store, user = _store_with_user()
    store.memberships.append(Membership(user_id=user.id, team_id=uuid4(), role="leader"))

    response = await _request("DELETE", "/api/me", _FakeSession(store), auth_header(user))

    assert response.status_code == 409
    # The account and its membership are untouched.
    assert user.id in store.users
    assert len(store.memberships) == 1


@pytest.mark.anyio
async def test_requires_authentication() -> None:
    store, _ = _store_with_user()
    response = await _request("GET", "/api/me/projects", _FakeSession(store), {})
    assert response.status_code == 401


# --- persistence-failure (500) paths --------------------------------------


@pytest.mark.anyio
async def test_update_profile_rolls_back_on_persistence_failure() -> None:
    store, user = _store_with_user()
    session = _FakeSession(store, commit_error=RuntimeError("db down"))
    response = await _request("PATCH", "/api/me", session, auth_header(user), {"name": "New Name"})
    assert response.status_code == 500
    assert session.rolled_back is True


@pytest.mark.anyio
async def test_change_password_rolls_back_on_persistence_failure() -> None:
    store, user = _store_with_user(password="old-password")
    session = _FakeSession(store, commit_error=RuntimeError("db down"))
    response = await _request(
        "PUT",
        "/api/me/password",
        session,
        auth_header(user),
        {"current_password": "old-password", "new_password": "a-new-password"},
    )
    assert response.status_code == 500
    assert session.rolled_back is True


@pytest.mark.anyio
async def test_delete_account_rolls_back_on_persistence_failure() -> None:
    from uuid import uuid4

    store, user = _store_with_user()
    store.memberships.append(Membership(user_id=user.id, team_id=uuid4(), role="member"))
    session = _FakeSession(store, commit_error=RuntimeError("db down"))
    response = await _request("DELETE", "/api/me", session, auth_header(user))
    assert response.status_code == 500
    assert session.rolled_back is True
