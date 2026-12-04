"""Integration tests for team management on ``/api/teams``.

Covers team detail/rename/delete, the cascade delete, and member list/add/
remove, including the role-based permissions (leader-only mutations, self-leave
for non-leaders, sole-leader protection). DB-free via an in-memory store whose
fake session serves the single-equality selects, column-selects, and the
member→user join these routes issue, plus add/delete/commit.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator
from typing import Any
from uuid import UUID, uuid4

import httpx2
import pytest

from app.db import get_session
from app.main import app
from app.models import (
    AgentSession,
    Analysis_Result,
    Experiment,
    ExperimentRun,
    Fix_Record,
    KB_Edge,
    KB_Node,
    Knowledge_Base,
    Membership,
    Paper,
    Project,
    Project_Transcript,
    Report,
    Team,
    User,
)
from app.security import hash_password
from tests.auth_helpers import auth_header
from tests.fake_session import FakeResult, filter_rows


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


class _Store:
    """In-memory rows keyed by type, for the team-management queries."""

    def __init__(self) -> None:
        self.data: dict[type, list[Any]] = {
            User: [],
            Team: [],
            Membership: [],
            Project: [],
            Paper: [],
            Experiment: [],
            ExperimentRun: [],
            Analysis_Result: [],
            Fix_Record: [],
            Report: [],
            AgentSession: [],
            Project_Transcript: [],
            Knowledge_Base: [],
            KB_Node: [],
            KB_Edge: [],
        }

    def add_rows(self, *rows: Any) -> None:
        for row in rows:
            self.data[type(row)].append(row)

    def count(self, model: type) -> int:
        return len(self.data[model])


class _FakeSession:
    """Serves the team routes' queries, the member join, column-selects, and deletes."""

    def __init__(self, store: _Store, commit_error: Exception | None = None) -> None:
        self._store = store
        self._commit_error = commit_error
        self.rolled_back = False

    async def __aenter__(self) -> _FakeSession:
        return self

    async def __aexit__(self, *exc: object) -> None:
        return None

    async def execute(self, statement: Any) -> FakeResult:
        descriptions = statement.column_descriptions
        entity = descriptions[0]["entity"]
        where = statement.whereclause
        rows = filter_rows(list(self._store.data[entity]), where)
        # The member-list join selects (Membership.user_id, User.name,
        # User.username, Membership.role) joined to User; synthesize the row
        # objects the route reads attributes off.
        if len(descriptions) == 4 and entity is Membership:
            users = {u.id: u for u in self._store.data[User]}
            memberships: list[Membership] = [m for m in rows if isinstance(m, Membership)]
            joined = [
                _Row(
                    user_id=m.user_id,
                    name=users[m.user_id].name,
                    username=users[m.user_id].username,
                    role=m.role,
                )
                for m in memberships
                if m.user_id in users
            ]
            joined.sort(key=lambda r: r.username)
            return FakeResult(list(joined))
        # Column-selects like select(Project.id) / select(Experiment.id) return
        # the single projected column's values.
        name = descriptions[0].get("name")
        if (
            len(descriptions) == 1
            and name in {"id", "team_id", "user_id"}
            and _is_column(statement)
        ):
            return FakeResult([getattr(row, name) for row in rows])
        return FakeResult(rows)

    def add(self, obj: object) -> None:
        self._store.data[type(obj)].append(obj)

    async def delete(self, obj: object) -> None:
        bucket = self._store.data[type(obj)]
        if obj in bucket:
            bucket.remove(obj)

    async def commit(self) -> None:
        if self._commit_error is not None:
            raise self._commit_error

    async def rollback(self) -> None:
        self.rolled_back = True


class _Row:
    """A tuple-like join row exposing named attributes."""

    def __init__(self, *, user_id: UUID, name: str, username: str, role: str) -> None:
        self.user_id = user_id
        self.name = name
        self.username = username
        self.role = role


def _is_column(statement: Any) -> bool:
    """True when the statement selects a single column, not a whole entity."""
    # A whole-entity select has the entity as its single column target; a column
    # select's first description names a specific column via ``expr``.
    expr = statement.column_descriptions[0].get("expr")
    return expr is not None and getattr(expr, "key", None) is not None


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


def _user(username: str) -> User:
    return User(name=username.title(), username=username, password_hash=hash_password("pw"))


def _team_with_leader() -> tuple[_Store, Team, User]:
    store = _Store()
    leader = _user("leader")
    team = Team(name="Vision Lab")
    store.add_rows(leader, team, Membership(user_id=leader.id, team_id=team.id, role="leader"))
    return store, team, leader


# --- GET /api/teams/{id} ---------------------------------------------------


@pytest.mark.anyio
async def test_get_team_returns_detail_with_role() -> None:
    store, team, leader = _team_with_leader()
    response = await _request(
        "GET", f"/api/teams/{team.id}", _FakeSession(store), auth_header(leader)
    )
    assert response.status_code == 200
    assert response.json() == {"id": str(team.id), "name": "Vision Lab", "role": "leader"}


@pytest.mark.anyio
async def test_get_team_forbidden_for_non_member() -> None:
    store, team, _ = _team_with_leader()
    outsider = _user("outsider")
    store.add_rows(outsider)
    response = await _request(
        "GET", f"/api/teams/{team.id}", _FakeSession(store), auth_header(outsider)
    )
    assert response.status_code == 403


# --- PATCH /api/teams/{id} -------------------------------------------------


@pytest.mark.anyio
async def test_rename_team_as_leader() -> None:
    store, team, leader = _team_with_leader()
    response = await _request(
        "PATCH",
        f"/api/teams/{team.id}",
        _FakeSession(store),
        auth_header(leader),
        {"name": "Renamed"},
    )
    assert response.status_code == 200
    assert response.json()["name"] == "Renamed"
    assert store.data[Team][0].name == "Renamed"


@pytest.mark.anyio
async def test_rename_team_forbidden_for_non_leader() -> None:
    store, team, _ = _team_with_leader()
    member = _user("member")
    store.add_rows(member, Membership(user_id=member.id, team_id=team.id, role="member"))
    response = await _request(
        "PATCH", f"/api/teams/{team.id}", _FakeSession(store), auth_header(member), {"name": "X"}
    )
    assert response.status_code == 403
    assert store.data[Team][0].name == "Vision Lab"


@pytest.mark.anyio
async def test_rename_team_rolls_back_on_failure() -> None:
    store, team, leader = _team_with_leader()
    session = _FakeSession(store, commit_error=RuntimeError("db down"))
    response = await _request(
        "PATCH", f"/api/teams/{team.id}", session, auth_header(leader), {"name": "Renamed"}
    )
    assert response.status_code == 500
    assert session.rolled_back is True


# --- DELETE /api/teams/{id} (cascade) --------------------------------------


@pytest.mark.anyio
async def test_delete_team_cascades_all_owned_rows() -> None:
    store, team, leader = _team_with_leader()
    member = _user("member")
    store.add_rows(member, Membership(user_id=member.id, team_id=team.id, role="member"))
    paper = Paper(source_ref="x")
    project = Project(name="P", team_id=team.id, paper_id=paper.id, created_by_user_id=leader.id)
    experiment = Experiment(project_id=project.id, name="E", number=1)
    kb = Knowledge_Base(team_id=team.id)
    node = KB_Node(knowledge_base_id=kb.id, paper_id=paper.id, embedding=[0.0])
    store.add_rows(
        paper,
        project,
        experiment,
        ExperimentRun(experiment_id=experiment.id, variant="baseline"),
        Analysis_Result(project_id=project.id),
        Fix_Record(project_id=project.id, category="dependencies", summary="x"),
        Report(project_id=project.id),
        AgentSession(project_id=project.id, team_id=team.id, started_by_user_id=leader.id),
        Project_Transcript(project_id=project.id, content="t"),
        kb,
        node,
        KB_Edge(
            knowledge_base_id=kb.id,
            src_node_id=node.id,
            dst_node_id=node.id,
            relationship="semantic",
        ),
    )

    response = await _request(
        "DELETE", f"/api/teams/{team.id}", _FakeSession(store), auth_header(leader)
    )

    assert response.status_code == 204
    # Everything the team owned is gone.
    for model in (
        Team,
        Membership,
        Project,
        Experiment,
        ExperimentRun,
        Analysis_Result,
        Fix_Record,
        Report,
        AgentSession,
        Knowledge_Base,
        KB_Node,
        KB_Edge,
    ):
        assert store.count(model) == 0, model.__name__
    # Team-agnostic rows (the user, the paper) survive.
    assert store.count(User) == 2
    assert store.count(Paper) == 1


@pytest.mark.anyio
async def test_delete_team_forbidden_for_non_leader() -> None:
    store, team, _ = _team_with_leader()
    member = _user("member")
    store.add_rows(member, Membership(user_id=member.id, team_id=team.id, role="member"))
    response = await _request(
        "DELETE", f"/api/teams/{team.id}", _FakeSession(store), auth_header(member)
    )
    assert response.status_code == 403
    assert store.count(Team) == 1


@pytest.mark.anyio
async def test_delete_team_rolls_back_on_failure() -> None:
    store, team, leader = _team_with_leader()
    session = _FakeSession(store, commit_error=RuntimeError("db down"))
    response = await _request("DELETE", f"/api/teams/{team.id}", session, auth_header(leader))
    assert response.status_code == 500
    assert session.rolled_back is True


# --- GET /api/teams/{id}/members -------------------------------------------


@pytest.mark.anyio
async def test_list_members_returns_all_with_roles() -> None:
    store, team, leader = _team_with_leader()
    member = _user("amember")
    store.add_rows(member, Membership(user_id=member.id, team_id=team.id, role="member"))
    response = await _request(
        "GET", f"/api/teams/{team.id}/members", _FakeSession(store), auth_header(leader)
    )
    assert response.status_code == 200
    body = response.json()
    # Ordered by username: amember before leader.
    assert [m["username"] for m in body] == ["amember", "leader"]
    assert {m["username"]: m["role"] for m in body} == {"amember": "member", "leader": "leader"}


# --- POST /api/teams/{id}/members ------------------------------------------


@pytest.mark.anyio
async def test_add_member_by_username_as_leader() -> None:
    store, team, leader = _team_with_leader()
    newbie = _user("newbie")
    store.add_rows(newbie)
    response = await _request(
        "POST",
        f"/api/teams/{team.id}/members",
        _FakeSession(store),
        auth_header(leader),
        {"username": "newbie"},
    )
    assert response.status_code == 201
    assert response.json() == {
        "user_id": str(newbie.id),
        "name": "Newbie",
        "username": "newbie",
        "role": "member",
    }
    assert store.count(Membership) == 2


@pytest.mark.anyio
async def test_add_member_unknown_username_404() -> None:
    store, team, leader = _team_with_leader()
    response = await _request(
        "POST",
        f"/api/teams/{team.id}/members",
        _FakeSession(store),
        auth_header(leader),
        {"username": "ghost"},
    )
    assert response.status_code == 404


@pytest.mark.anyio
async def test_add_member_already_a_member_409() -> None:
    store, team, leader = _team_with_leader()
    member = _user("member")
    store.add_rows(member, Membership(user_id=member.id, team_id=team.id, role="member"))
    response = await _request(
        "POST",
        f"/api/teams/{team.id}/members",
        _FakeSession(store),
        auth_header(leader),
        {"username": "member"},
    )
    assert response.status_code == 409


@pytest.mark.anyio
async def test_add_member_forbidden_for_non_leader() -> None:
    store, team, _ = _team_with_leader()
    member = _user("member")
    newbie = _user("newbie")
    store.add_rows(member, newbie, Membership(user_id=member.id, team_id=team.id, role="member"))
    response = await _request(
        "POST",
        f"/api/teams/{team.id}/members",
        _FakeSession(store),
        auth_header(member),
        {"username": "newbie"},
    )
    assert response.status_code == 403


@pytest.mark.anyio
async def test_add_member_rolls_back_on_failure() -> None:
    store, team, leader = _team_with_leader()
    newbie = _user("newbie")
    store.add_rows(newbie)
    session = _FakeSession(store, commit_error=RuntimeError("db down"))
    response = await _request(
        "POST",
        f"/api/teams/{team.id}/members",
        session,
        auth_header(leader),
        {"username": "newbie"},
    )
    assert response.status_code == 500
    assert session.rolled_back is True


# --- DELETE /api/teams/{id}/members/{user_id} ------------------------------


@pytest.mark.anyio
async def test_leader_removes_a_member() -> None:
    store, team, leader = _team_with_leader()
    member = _user("member")
    store.add_rows(member, Membership(user_id=member.id, team_id=team.id, role="member"))
    response = await _request(
        "DELETE",
        f"/api/teams/{team.id}/members/{member.id}",
        _FakeSession(store),
        auth_header(leader),
    )
    assert response.status_code == 204
    assert store.count(Membership) == 1  # only the leader remains


@pytest.mark.anyio
async def test_member_can_remove_themselves() -> None:
    store, team, _ = _team_with_leader()
    member = _user("member")
    store.add_rows(member, Membership(user_id=member.id, team_id=team.id, role="member"))
    response = await _request(
        "DELETE",
        f"/api/teams/{team.id}/members/{member.id}",
        _FakeSession(store),
        auth_header(member),
    )
    assert response.status_code == 204
    assert store.count(Membership) == 1


@pytest.mark.anyio
async def test_member_cannot_remove_another_member() -> None:
    store, team, _ = _team_with_leader()
    member = _user("member")
    other = _user("other")
    store.add_rows(
        member,
        other,
        Membership(user_id=member.id, team_id=team.id, role="member"),
        Membership(user_id=other.id, team_id=team.id, role="member"),
    )
    response = await _request(
        "DELETE",
        f"/api/teams/{team.id}/members/{other.id}",
        _FakeSession(store),
        auth_header(member),
    )
    assert response.status_code == 403
    assert store.count(Membership) == 3


@pytest.mark.anyio
async def test_cannot_remove_the_leader() -> None:
    store, team, leader = _team_with_leader()
    response = await _request(
        "DELETE",
        f"/api/teams/{team.id}/members/{leader.id}",
        _FakeSession(store),
        auth_header(leader),
    )
    assert response.status_code == 409
    assert store.count(Membership) == 1


@pytest.mark.anyio
async def test_remove_unknown_member_404() -> None:
    store, team, leader = _team_with_leader()
    response = await _request(
        "DELETE",
        f"/api/teams/{team.id}/members/{uuid4()}",
        _FakeSession(store),
        auth_header(leader),
    )
    assert response.status_code == 404


@pytest.mark.anyio
async def test_remove_member_rolls_back_on_failure() -> None:
    store, team, leader = _team_with_leader()
    member = _user("member")
    store.add_rows(member, Membership(user_id=member.id, team_id=team.id, role="member"))
    session = _FakeSession(store, commit_error=RuntimeError("db down"))
    response = await _request(
        "DELETE",
        f"/api/teams/{team.id}/members/{member.id}",
        session,
        auth_header(leader),
    )
    assert response.status_code == 500
    assert session.rolled_back is True
