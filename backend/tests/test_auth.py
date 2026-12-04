"""Integration tests for the sign-up and login routes.

``POST /api/users`` and ``POST /api/sessions`` run DB-free here: an in-memory
store holds Users, and a fake session serves the username lookup (honouring the
``WHERE`` predicate) and the sign-up insert. A commit that raises
``IntegrityError`` drives the duplicate-username race path. Login success is
asserted by decoding the returned token back to the user id, so the token is
genuinely valid rather than merely present.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator
from typing import Any

import httpx2
import pytest
from sqlalchemy.exc import IntegrityError

from app.db import get_session
from app.main import app
from app.models import User
from app.security import decode_token, hash_password
from tests.fake_session import FakeResult, filter_rows


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


class _Store:
    def __init__(self) -> None:
        self.users: list[User] = []

    def rows(self, model: type) -> list[object]:
        tables: dict[type, list[object]] = {User: list(self.users)}
        return tables[model]


class _FakeSession:
    """Serves the username lookup and buffers the sign-up insert.

    ``commit`` optionally raises ``commit_error`` (to drive the duplicate-race
    path) or a queued ``IntegrityError``; otherwise it flushes pending users.
    """

    def __init__(self, store: _Store, commit_error: Exception | None = None) -> None:
        self._store = store
        self._commit_error = commit_error
        self._pending: list[object] = []
        self.rolled_back = False

    async def __aenter__(self) -> _FakeSession:
        return self

    async def __aexit__(self, *exc: object) -> None:
        return None

    async def execute(self, statement: Any) -> FakeResult:
        entity = statement.column_descriptions[0]["entity"]
        return FakeResult(filter_rows(self._store.rows(entity), statement.whereclause))

    def add(self, obj: object) -> None:
        self._pending.append(obj)

    async def commit(self) -> None:
        if self._commit_error is not None:
            raise self._commit_error
        for obj in self._pending:
            if isinstance(obj, User):
                self._store.users.append(obj)
        self._pending.clear()

    async def rollback(self) -> None:
        self.rolled_back = True
        self._pending.clear()


def _override_session(session: _FakeSession):
    async def _dependency() -> AsyncGenerator[_FakeSession]:
        yield session

    return _dependency


async def _post(path: str, session: _FakeSession, json: object) -> httpx2.Response:
    app.dependency_overrides[get_session] = _override_session(session)
    try:
        transport = httpx2.ASGITransport(app=app)
        async with httpx2.AsyncClient(transport=transport, base_url="http://test") as client:
            return await client.post(path, json=json)
    finally:
        app.dependency_overrides.clear()


# --- POST /api/users (sign-up) --------------------------------------------

_SIGNUP_BODY = {"name": "Ada", "username": "ada", "password": "s3cretpw!"}
_DISABLED = "Account creation is disabled during the Kiroween judging period."


@pytest.fixture
def signup_enabled(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PAPERSTEIN_SIGNUP_ENABLED", "true")


@pytest.mark.anyio
async def test_sign_up_is_disabled_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("PAPERSTEIN_SIGNUP_ENABLED", raising=False)
    store = _Store()

    response = await _post("/api/users", _FakeSession(store), _SIGNUP_BODY)

    assert response.status_code == 403
    assert response.json()["detail"] == _DISABLED
    assert store.users == []


@pytest.mark.anyio
@pytest.mark.parametrize("value", ["1", "true", "TRUE", "Yes", " yes "])
async def test_sign_up_is_enabled_by_truthy_values(
    monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    monkeypatch.setenv("PAPERSTEIN_SIGNUP_ENABLED", value)
    store = _Store()

    response = await _post("/api/users", _FakeSession(store), _SIGNUP_BODY)

    assert response.status_code == 201
    assert len(store.users) == 1


@pytest.mark.anyio
@pytest.mark.parametrize("value", ["", "0", "false", "no", "on", "enabled", "2"])
async def test_sign_up_stays_disabled_for_unknown_values(
    monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    monkeypatch.setenv("PAPERSTEIN_SIGNUP_ENABLED", value)
    store = _Store()

    response = await _post("/api/users", _FakeSession(store), _SIGNUP_BODY)

    assert response.status_code == 403
    assert store.users == []


@pytest.mark.anyio
async def test_login_works_while_sign_up_is_disabled(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("PAPERSTEIN_SIGNUP_ENABLED", raising=False)
    store = _Store()
    store.users.append(User(name="Ada", username="ada", password_hash=hash_password("s3cretpw!")))

    response = await _post(
        "/api/sessions", _FakeSession(store), {"username": "ada", "password": "s3cretpw!"}
    )

    assert response.status_code == 200


@pytest.mark.anyio
async def test_sign_up_creates_a_user_and_returns_its_identity(signup_enabled: None) -> None:
    store = _Store()
    session = _FakeSession(store)

    response = await _post(
        "/api/users",
        session,
        {"name": "Ada Lovelace", "username": "ada", "password": "s3cretpw!"},
    )

    assert response.status_code == 201
    body = response.json()
    assert body["name"] == "Ada Lovelace"
    assert body["username"] == "ada"
    assert "password" not in body and "password_hash" not in body
    # The user was persisted with a bcrypt hash, not the plaintext.
    assert len(store.users) == 1
    assert store.users[0].password_hash != "s3cretpw!"


@pytest.mark.anyio
async def test_sign_up_rejects_a_taken_username(signup_enabled: None) -> None:
    store = _Store()
    store.users.append(User(name="Existing", username="ada", password_hash=hash_password("x")))
    session = _FakeSession(store)

    response = await _post(
        "/api/users",
        session,
        {"name": "Another Ada", "username": "ada", "password": "s3cretpw!"},
    )

    assert response.status_code == 409
    assert response.json()["detail"] == "Username already taken"
    assert len(store.users) == 1


@pytest.mark.anyio
async def test_sign_up_handles_the_unique_constraint_race(signup_enabled: None) -> None:
    # The pre-check passes but commit loses the race and hits the DB unique
    # constraint; the route must translate that to a clean 409 and roll back.
    store = _Store()
    session = _FakeSession(store, commit_error=IntegrityError("insert", {}, Exception("dup")))

    response = await _post(
        "/api/users",
        session,
        {"name": "Ada", "username": "ada", "password": "s3cretpw!"},
    )

    assert response.status_code == 409
    assert session.rolled_back is True


@pytest.mark.anyio
async def test_sign_up_rejects_a_short_password(signup_enabled: None) -> None:
    store = _Store()
    session = _FakeSession(store)

    response = await _post(
        "/api/users",
        session,
        {"name": "Ada", "username": "ada", "password": "short"},
    )

    assert response.status_code == 422
    assert store.users == []


# --- POST /api/sessions (login) -------------------------------------------


@pytest.mark.anyio
async def test_login_returns_a_valid_token_for_correct_credentials() -> None:
    store = _Store()
    user = User(name="Ada", username="ada", password_hash=hash_password("s3cretpw!"))
    store.users.append(user)
    session = _FakeSession(store)

    response = await _post("/api/sessions", session, {"username": "ada", "password": "s3cretpw!"})

    assert response.status_code == 200
    body = response.json()
    assert body["token_type"] == "bearer"
    assert body["user"] == {"id": str(user.id), "name": "Ada", "username": "ada"}
    # The token is genuinely valid and identifies the user.
    assert decode_token(body["access_token"]) == user.id


@pytest.mark.anyio
async def test_login_rejects_a_wrong_password() -> None:
    store = _Store()
    store.users.append(User(name="Ada", username="ada", password_hash=hash_password("right")))
    session = _FakeSession(store)

    response = await _post("/api/sessions", session, {"username": "ada", "password": "wrong"})

    assert response.status_code == 401
    assert response.json()["detail"] == "Incorrect username or password"


@pytest.mark.anyio
async def test_login_rejects_an_unknown_username() -> None:
    store = _Store()
    session = _FakeSession(store)

    response = await _post("/api/sessions", session, {"username": "nobody", "password": "whatever"})

    assert response.status_code == 401
    # Same generic message as a wrong password: never reveal which failed.
    assert response.json()["detail"] == "Incorrect username or password"
