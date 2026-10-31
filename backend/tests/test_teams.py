"""Integration tests for the Team-creation route.

Covers ``POST /api/teams`` without a live Postgres connection. The route creates
three rows in one transaction — a :class:`~app.models.Team`, a single
``leader`` :class:`~app.models.Membership` for the acting User, and exactly one
:class:`~app.models.Knowledge_Base` for the new Team (Req 10.1, 10.3, 10.6,
14.1) — so the tests assert all three were persisted, that a missing or bad
``X-Auth-Reference`` and a blank team ``name`` are rejected before anything is
written, and that a persistence failure rolls the whole transaction back leaving
no partial rows.

The suite runs DB-free: a small in-memory :class:`_Store` holds the seeded
Users and the rows the route writes, and a :class:`_FakeSession` serves the
``get_current_user`` lookup (honouring the ``WHERE`` filter through the shared
:func:`tests.fake_session.filter_rows`) and the route's ``add``/``commit``. A
:class:`_CommitFailingSession` reuses the same store but raises on ``commit`` to
drive the rollback/500 path. The real SQL and the KB ``team_id`` unique
constraint run against the Postgres service container in CI.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator

import httpx2
import pytest

from app.db import get_session
from app.main import app
from app.models import Knowledge_Base, Membership, Team, User
from tests.fake_session import FakeResult, filter_rows

_AUTH_REFERENCE = "auth-ref-team"


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


class _Store:
    """The in-memory backing store the fake session reads and writes.

    ``users`` is seeded so ``get_current_user`` can resolve the acting User;
    ``teams``, ``memberships`` and ``knowledge_bases`` collect the rows the route
    persists so a test can assert exactly what was written.
    """

    def __init__(self) -> None:
        self.users: list[User] = []
        self.teams: list[Team] = []
        self.memberships: list[Membership] = []
        self.knowledge_bases: list[Knowledge_Base] = []

    def rows(self, model: type) -> list[object]:
        """Return the stored rows of ``model`` for a ``select`` query."""
        tables: dict[type, list[object]] = {
            User: list(self.users),
            Team: list(self.teams),
            Membership: list(self.memberships),
            Knowledge_Base: list(self.knowledge_bases),
        }
        return tables[model]


class _FakeSession:
    """A fake async session over a shared :class:`_Store`.

    ``execute`` serves the ``select(User).where(...)`` lookup
    :func:`app.deps.get_current_user` issues, honouring the ``WHERE`` predicate
    through :func:`tests.fake_session.filter_rows`. ``add`` buffers the route's
    pending rows and ``commit`` flushes them into the store; ``rollback`` drops
    the buffer so a failed transaction leaves no partial rows.
    """

    def __init__(self, store: _Store) -> None:
        self._store = store
        self._pending: list[object] = []

    async def __aenter__(self) -> _FakeSession:
        return self

    async def __aexit__(self, *exc: object) -> None:
        return None

    async def execute(self, statement: object) -> FakeResult:
        entity = statement.column_descriptions[0]["entity"]  # type: ignore[attr-defined]
        rows = filter_rows(self._store.rows(entity), statement.whereclause)  # type: ignore[attr-defined]
        return FakeResult(rows)

    def add(self, obj: object) -> None:
        self._pending.append(obj)

    async def commit(self) -> None:
        for obj in self._pending:
            if isinstance(obj, Team):
                self._store.teams.append(obj)
            elif isinstance(obj, Membership):
                self._store.memberships.append(obj)
            elif isinstance(obj, Knowledge_Base):
                self._store.knowledge_bases.append(obj)
        self._pending.clear()

    async def rollback(self) -> None:
        self._pending.clear()


class _CommitFailingSession(_FakeSession):
    """A :class:`_FakeSession` whose ``commit`` always raises.

    Drives the route's persistence-failure branch: ``commit`` raises before any
    row reaches the store, the route catches it, calls ``rollback`` (recorded in
    :attr:`rolled_back`), and surfaces a ``500`` so no partial rows remain.
    """

    def __init__(self, store: _Store) -> None:
        super().__init__(store)
        self.rolled_back = False

    async def commit(self) -> None:
        raise RuntimeError("commit failed")

    async def rollback(self) -> None:
        self.rolled_back = True
        await super().rollback()


def _override_session(session: _FakeSession):
    """Build a ``get_session`` override yielding the given fake session."""

    async def _dependency() -> AsyncGenerator[_FakeSession]:
        yield session

    return _dependency


async def _post_team(
    session: _FakeSession, headers: dict[str, str], json: object
) -> httpx2.Response:
    """Drive ``POST /api/teams`` against the given fake session."""
    app.dependency_overrides[get_session] = _override_session(session)
    try:
        transport = httpx2.ASGITransport(app=app)
        async with httpx2.AsyncClient(transport=transport, base_url="http://test") as client:
            return await client.post("/api/teams", headers=headers, json=json)
    finally:
        app.dependency_overrides.clear()


def _seeded_store() -> tuple[_Store, User]:
    """Return a store seeded with the acting User and that User."""
    store = _Store()
    user = User(name="Ada", auth_reference=_AUTH_REFERENCE)
    store.users.append(user)
    return store, user


@pytest.mark.anyio
async def test_create_team_persists_team_leader_membership_and_knowledge_base() -> None:
    store, user = _seeded_store()
    session = _FakeSession(store)

    response = await _post_team(
        session, {"X-Auth-Reference": _AUTH_REFERENCE}, {"name": "Reproducers"}
    )

    assert response.status_code == 201
    body = response.json()
    assert body["name"] == "Reproducers"

    # Exactly one Team persisted, named by the request.
    assert len(store.teams) == 1
    team = store.teams[0]
    assert body["id"] == str(team.id)
    assert team.name == "Reproducers"

    # Exactly one Membership: the acting User as leader of the new Team.
    assert len(store.memberships) == 1
    membership = store.memberships[0]
    assert membership.user_id == user.id
    assert membership.team_id == team.id
    assert membership.role == "leader"
    assert body["membership_id"] == str(membership.id)

    # Exactly one Knowledge_Base owned by the new Team.
    assert len(store.knowledge_bases) == 1
    assert store.knowledge_bases[0].team_id == team.id


@pytest.mark.anyio
async def test_repeated_creation_keeps_one_leader_and_knowledge_base_per_team() -> None:
    store, user = _seeded_store()
    session = _FakeSession(store)

    # The SAME authenticated User creates two differently-named Teams in turn.
    first = await _post_team(
        session, {"X-Auth-Reference": _AUTH_REFERENCE}, {"name": "Reproducers"}
    )
    second = await _post_team(session, {"X-Auth-Reference": _AUTH_REFERENCE}, {"name": "Reviewers"})

    assert first.status_code == 201
    assert second.status_code == 201

    # Exactly two Teams, one per request name.
    assert len(store.teams) == 2
    assert {team.name for team in store.teams} == {"Reproducers", "Reviewers"}
    team_ids = {team.id for team in store.teams}

    # Exactly two Memberships: each a leader for the acting User, grouped so that
    # every Team has exactly one leader Membership (Req 10.3 across creations).
    assert len(store.memberships) == 2
    leaders_by_team: dict[object, list[Membership]] = {}
    for membership in store.memberships:
        leaders_by_team.setdefault(membership.team_id, []).append(membership)
    assert set(leaders_by_team) == team_ids
    for team_id, memberships in leaders_by_team.items():
        assert len(memberships) == 1
        assert memberships[0].role == "leader"
        assert memberships[0].user_id == user.id
        assert memberships[0].team_id == team_id

    # Exactly two Knowledge_Bases: one per Team (Req 14.1 across creations).
    assert len(store.knowledge_bases) == 2
    kbs_by_team: dict[object, list[Knowledge_Base]] = {}
    for kb in store.knowledge_bases:
        kbs_by_team.setdefault(kb.team_id, []).append(kb)
    assert set(kbs_by_team) == team_ids
    for knowledge_bases in kbs_by_team.values():
        assert len(knowledge_bases) == 1


@pytest.mark.anyio
async def test_create_team_rejects_missing_auth_header() -> None:
    store, _ = _seeded_store()
    session = _FakeSession(store)

    # No X-Auth-Reference header: FastAPI rejects the missing required header
    # with 422 before the handler runs, so no rows are written.
    response = await _post_team(session, {}, {"name": "Reproducers"})

    assert response.status_code == 422
    assert store.teams == []
    assert store.memberships == []
    assert store.knowledge_bases == []


@pytest.mark.anyio
async def test_create_team_rejects_blank_auth_header() -> None:
    store, _ = _seeded_store()
    session = _FakeSession(store)

    # A present-but-blank header is rejected as 401 by get_current_user before
    # any row is written.
    response = await _post_team(session, {"X-Auth-Reference": "   "}, {"name": "Reproducers"})

    assert response.status_code == 401
    assert store.teams == []


@pytest.mark.anyio
async def test_create_team_rejects_unknown_auth_reference() -> None:
    store, _ = _seeded_store()
    session = _FakeSession(store)

    # A well-formed header that resolves to no seeded User yields 401.
    response = await _post_team(session, {"X-Auth-Reference": "nobody"}, {"name": "Reproducers"})

    assert response.status_code == 401
    assert store.teams == []


@pytest.mark.anyio
async def test_create_team_rejects_blank_name() -> None:
    store, _ = _seeded_store()
    session = _FakeSession(store)

    # A blank team name fails the request model's min_length=1 at the edge, so
    # FastAPI returns 422 before the handler runs and nothing is written.
    response = await _post_team(session, {"X-Auth-Reference": _AUTH_REFERENCE}, {"name": ""})

    assert response.status_code == 422
    assert store.teams == []
    assert store.memberships == []
    assert store.knowledge_bases == []


@pytest.mark.anyio
async def test_create_team_rolls_back_on_persistence_failure() -> None:
    store, _ = _seeded_store()
    session = _CommitFailingSession(store)

    response = await _post_team(
        session, {"X-Auth-Reference": _AUTH_REFERENCE}, {"name": "Reproducers"}
    )

    assert response.status_code == 500
    assert session.rolled_back is True
    # The rolled-back transaction left no partial Team, Membership, or KB.
    assert store.teams == []
    assert store.memberships == []
    assert store.knowledge_bases == []
