"""Integration tests for project update and delete on ``/api/projects``.

Covers ``PATCH /api/projects/{id}`` (name/visibility, owning-team leader only)
and ``DELETE /api/projects/{id}`` (leader only, cascades the project's children).
DB-free via an in-memory store whose fake session serves the single-equality
selects, the ``Experiment.id`` column-select, and ``add``/``delete``/``commit``.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator
from typing import Any
from uuid import uuid4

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
    Membership,
    Paper,
    Project,
    Project_Transcript,
    Report,
    Role,
    User,
)
from tests.auth_helpers import auth_header, make_user
from tests.fake_session import FakeResult, filter_rows


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


class _Store:
    def __init__(self) -> None:
        self.data: dict[type, list[Any]] = {
            User: [],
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
        }

    def add_rows(self, *rows: Any) -> None:
        for row in rows:
            self.data[type(row)].append(row)

    def count(self, model: type) -> int:
        return len(self.data[model])


class _FakeSession:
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
        rows = filter_rows(list(self._store.data[entity]), statement.whereclause)
        # select(Experiment.id) projects the id column.
        expr = description.get("expr")
        if entity is Experiment and expr is not None and getattr(expr, "key", None) == "id":
            return FakeResult([e.id for e in rows if isinstance(e, Experiment)])
        return FakeResult(rows)

    def add(self, obj: object) -> None:
        if obj not in self._store.data[type(obj)]:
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


def _team_project(role: Role = "leader") -> tuple[_Store, Project, User]:
    """A store with a project and an acting user holding ``role`` in its team."""
    store = _Store()
    user = make_user(username="actor")
    team_id = uuid4()
    paper = Paper(source_ref="x")
    project = Project(
        name="Original", team_id=team_id, paper_id=paper.id, created_by_user_id=user.id
    )
    store.add_rows(user, paper, project, Membership(user_id=user.id, team_id=team_id, role=role))
    return store, project, user


# --- PATCH /api/projects/{id} ----------------------------------------------


@pytest.mark.anyio
async def test_update_project_name_and_visibility_as_leader() -> None:
    store, project, leader = _team_project()
    response = await _request(
        "PATCH",
        f"/api/projects/{project.id}",
        _FakeSession(store),
        auth_header(leader),
        {"name": "Renamed", "visibility": "public"},
    )
    assert response.status_code == 200
    assert response.json()["name"] == "Renamed"
    assert store.data[Project][0].name == "Renamed"
    assert store.data[Project][0].visibility == "public"


@pytest.mark.anyio
async def test_update_project_name_only() -> None:
    store, project, leader = _team_project()
    response = await _request(
        "PATCH",
        f"/api/projects/{project.id}",
        _FakeSession(store),
        auth_header(leader),
        {"name": "N"},
    )
    assert response.status_code == 200
    assert store.data[Project][0].name == "N"
    # Visibility untouched (still the default private).
    assert store.data[Project][0].visibility == "private"


@pytest.mark.anyio
async def test_update_project_requires_at_least_one_field() -> None:
    store, project, leader = _team_project()
    response = await _request(
        "PATCH", f"/api/projects/{project.id}", _FakeSession(store), auth_header(leader), {}
    )
    assert response.status_code == 422


@pytest.mark.anyio
async def test_update_project_forbidden_for_non_leader() -> None:
    store, project, member = _team_project(role="member")
    response = await _request(
        "PATCH",
        f"/api/projects/{project.id}",
        _FakeSession(store),
        auth_header(member),
        {"name": "N"},
    )
    assert response.status_code == 403
    assert store.data[Project][0].name == "Original"


@pytest.mark.anyio
async def test_update_project_forbidden_for_non_member() -> None:
    store, project, _ = _team_project()
    outsider = make_user(username="outsider")
    store.add_rows(outsider)
    response = await _request(
        "PATCH",
        f"/api/projects/{project.id}",
        _FakeSession(store),
        auth_header(outsider),
        {"name": "N"},
    )
    assert response.status_code == 403


@pytest.mark.anyio
async def test_update_project_unknown_id_404() -> None:
    store, _, leader = _team_project()
    response = await _request(
        "PATCH", f"/api/projects/{uuid4()}", _FakeSession(store), auth_header(leader), {"name": "N"}
    )
    assert response.status_code == 404


@pytest.mark.anyio
async def test_update_project_malformed_id_400() -> None:
    store, _, leader = _team_project()
    response = await _request(
        "PATCH", "/api/projects/not-a-uuid", _FakeSession(store), auth_header(leader), {"name": "N"}
    )
    assert response.status_code == 400


@pytest.mark.anyio
async def test_update_project_rolls_back_on_failure() -> None:
    store, project, leader = _team_project()
    session = _FakeSession(store, commit_error=RuntimeError("db down"))
    response = await _request(
        "PATCH", f"/api/projects/{project.id}", session, auth_header(leader), {"name": "N"}
    )
    assert response.status_code == 500
    assert session.rolled_back is True


# --- DELETE /api/projects/{id} ---------------------------------------------


@pytest.mark.anyio
async def test_delete_project_cascades_children() -> None:
    store, project, leader = _team_project()
    experiment = Experiment(project_id=project.id, name="E", number=1)
    store.add_rows(
        experiment,
        ExperimentRun(experiment_id=experiment.id, variant="baseline"),
        Analysis_Result(project_id=project.id),
        Fix_Record(project_id=project.id, category="dependencies", summary="x"),
        Report(project_id=project.id),
        AgentSession(project_id=project.id, team_id=project.team_id, started_by_user_id=leader.id),
        Project_Transcript(project_id=project.id, content="t"),
    )

    response = await _request(
        "DELETE", f"/api/projects/{project.id}", _FakeSession(store), auth_header(leader)
    )

    assert response.status_code == 204
    for model in (
        Project,
        Experiment,
        ExperimentRun,
        Analysis_Result,
        Fix_Record,
        Report,
        AgentSession,
        Project_Transcript,
    ):
        assert store.count(model) == 0, model.__name__
    # The paper is project-agnostic and survives.
    assert store.count(Paper) == 1


@pytest.mark.anyio
async def test_delete_project_forbidden_for_non_leader() -> None:
    store, project, member = _team_project(role="member")
    response = await _request(
        "DELETE", f"/api/projects/{project.id}", _FakeSession(store), auth_header(member)
    )
    assert response.status_code == 403
    assert store.count(Project) == 1


@pytest.mark.anyio
async def test_delete_project_unknown_id_404() -> None:
    store, _, leader = _team_project()
    response = await _request(
        "DELETE", f"/api/projects/{uuid4()}", _FakeSession(store), auth_header(leader)
    )
    assert response.status_code == 404


@pytest.mark.anyio
async def test_delete_project_rolls_back_on_failure() -> None:
    store, project, leader = _team_project()
    session = _FakeSession(store, commit_error=RuntimeError("db down"))
    response = await _request("DELETE", f"/api/projects/{project.id}", session, auth_header(leader))
    assert response.status_code == 500
    assert session.rolled_back is True


@pytest.mark.anyio
async def test_requires_authentication() -> None:
    store, project, _ = _team_project()
    response = await _request("DELETE", f"/api/projects/{project.id}", _FakeSession(store), {})
    assert response.status_code == 401
