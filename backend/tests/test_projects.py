"""Integration tests for ``POST /api/teams/{team_id}/projects``.

These tests never open a live Postgres connection. The
:func:`app.db.get_session` dependency is overridden with a fake async session
that records ``add``/``commit``/``rollback`` (and, for the failure path, raises
on ``commit``), and :func:`app.deps.require_team_member` is overridden to supply
the acting Membership for the member paths. The ``403`` non-member path lets the
real guard run against a fake session that resolves no Membership. The app is
driven in-process through httpx2's ASGI transport; the real transactional
persistence is exercised against the Postgres service container in CI.
"""

from typing import Any
from uuid import UUID, uuid4

import httpx2
import pytest

from app import deps
from app.db import get_session
from app.main import app
from app.models import Membership, Paper, Project, Repository_Reference
from app.routes import projects

_TEAM_ID = UUID(int=1)
_USER_ID = UUID(int=2)


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


class _FakeSession:
    """A fake async session recording ``add``/``commit``/``rollback``.

    When ``commit_error`` is set, :meth:`commit` raises it (the ``500`` path) so
    the handler's rollback is exercised and no data is persisted; otherwise
    :meth:`commit` marks the session committed. :meth:`add` records every added
    instance so tests can assert which rows would have been persisted.
    """

    def __init__(self, commit_error: Exception | None = None) -> None:
        self._commit_error = commit_error
        self.added: list[Any] = []
        self.committed = False
        self.rolled_back = False

    def add(self, instance: Any) -> None:
        self.added.append(instance)

    async def commit(self) -> None:
        if self._commit_error is not None:
            raise self._commit_error
        self.committed = True

    async def rollback(self) -> None:
        self.rolled_back = True


def _override_session(session: _FakeSession):
    """Build a ``get_session`` override yielding the given fake session."""

    async def _dependency():
        yield session

    return _dependency


def _override_membership():
    """Build a ``require_team_member`` override yielding the acting Membership."""

    async def _dependency() -> Membership:
        return Membership(id=uuid4(), user_id=_USER_ID, team_id=_TEAM_ID, role="member")

    return _dependency


@pytest.mark.anyio
async def test_submit_project_without_repo_returns_201(monkeypatch: pytest.MonkeyPatch) -> None:
    launched: list[UUID] = []
    monkeypatch.setattr(
        projects,
        "launch_pipeline",
        lambda project_id, started_by_user_id: launched.append(project_id),
    )
    session = _FakeSession()
    app.dependency_overrides[get_session] = _override_session(session)
    app.dependency_overrides[deps.require_team_member] = _override_membership()
    try:
        transport = httpx2.ASGITransport(app=app)
        async with httpx2.AsyncClient(transport=transport, base_url="http://test") as client:
            response = await client.post(
                f"/api/teams/{_TEAM_ID}/projects",
                json={"source_ref": "arxiv:1234.5678"},
            )
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 201
    body = response.json()
    assert body["status"] == "submitted"
    assert UUID(body["id"])
    # A Paper and a Project were persisted in one committed transaction; no repo.
    assert session.committed is True
    assert session.rolled_back is False
    papers = [added for added in session.added if isinstance(added, Paper)]
    projects_added = [added for added in session.added if isinstance(added, Project)]
    repos = [added for added in session.added if isinstance(added, Repository_Reference)]
    assert len(papers) == 1
    assert papers[0].source_ref == "arxiv:1234.5678"
    assert papers[0].repository_reference_id is None
    assert len(repos) == 0
    assert len(projects_added) == 1
    project = projects_added[0]
    assert project.status == "submitted"
    assert project.visibility == "private"
    assert project.team_id == _TEAM_ID
    assert project.created_by_user_id == _USER_ID
    assert project.paper_id == papers[0].id
    # The pipeline was launched exactly once for the created Project.
    assert launched == [UUID(body["id"])]


@pytest.mark.anyio
async def test_submit_project_with_repo_returns_201(monkeypatch: pytest.MonkeyPatch) -> None:
    launched: list[UUID] = []
    monkeypatch.setattr(
        projects,
        "launch_pipeline",
        lambda project_id, started_by_user_id: launched.append(project_id),
    )
    session = _FakeSession()
    app.dependency_overrides[get_session] = _override_session(session)
    app.dependency_overrides[deps.require_team_member] = _override_membership()
    try:
        transport = httpx2.ASGITransport(app=app)
        async with httpx2.AsyncClient(transport=transport, base_url="http://test") as client:
            response = await client.post(
                f"/api/teams/{_TEAM_ID}/projects",
                json={
                    "source_ref": "arxiv:1234.5678",
                    "repository_url": "https://github.com/octocat/Hello-World",
                },
            )
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 201
    assert response.json()["status"] == "submitted"
    assert session.committed is True
    papers = [added for added in session.added if isinstance(added, Paper)]
    repos = [added for added in session.added if isinstance(added, Repository_Reference)]
    assert len(repos) == 1
    repo = repos[0]
    assert repo.host_url == "https://github.com/octocat/Hello-World"
    assert repo.owner == "octocat"
    assert repo.name == "Hello-World"
    # The Repository_Reference is associated with the Paper.
    assert papers[0].repository_reference_id == repo.id
    assert launched == [UUID(response.json()["id"])]


@pytest.mark.anyio
async def test_submit_project_with_only_repo_returns_201(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(projects, "launch_pipeline", lambda project_id, started_by_user_id: None)
    session = _FakeSession()
    app.dependency_overrides[get_session] = _override_session(session)
    app.dependency_overrides[deps.require_team_member] = _override_membership()
    try:
        transport = httpx2.ASGITransport(app=app)
        async with httpx2.AsyncClient(transport=transport, base_url="http://test") as client:
            response = await client.post(
                f"/api/teams/{_TEAM_ID}/projects",
                json={"repository_url": "https://github.com/octocat/Hello-World"},
            )
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 201
    papers = [added for added in session.added if isinstance(added, Paper)]
    projects_added = [added for added in session.added if isinstance(added, Project)]
    # With no source_ref, the Project name derives from the repository URL.
    assert papers[0].source_ref == ""
    assert projects_added[0].name == "https://github.com/octocat/Hello-World"


@pytest.mark.anyio
async def test_submit_project_both_omitted_returns_422() -> None:
    session = _FakeSession()
    app.dependency_overrides[get_session] = _override_session(session)
    app.dependency_overrides[deps.require_team_member] = _override_membership()
    try:
        transport = httpx2.ASGITransport(app=app)
        async with httpx2.AsyncClient(transport=transport, base_url="http://test") as client:
            response = await client.post(f"/api/teams/{_TEAM_ID}/projects", json={})
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 422
    # No Project (or any row) was created.
    assert session.added == []
    assert session.committed is False


@pytest.mark.anyio
@pytest.mark.parametrize(
    "repository_url",
    [
        # Wrong host: not github.com.
        "https://gitlab.com/octocat/Hello-World",
        # A query string must not be absorbed into the repository name.
        "https://github.com/octocat/Hello-World?x=1",
        # A fragment must not be absorbed into the repository name.
        "https://github.com/octocat/Hello-World#frag",
        # An extra trailing path segment is more than {owner}/{name}.
        "https://github.com/octocat/Hello-World/extra",
        # A trailing slash leaves an empty third segment.
        "https://github.com/octocat/Hello-World/",
        # A non-https scheme is rejected.
        "http://github.com/octocat/Hello-World",
    ],
)
async def test_submit_project_bad_url_returns_422_with_no_project(repository_url: str) -> None:
    session = _FakeSession()
    app.dependency_overrides[get_session] = _override_session(session)
    app.dependency_overrides[deps.require_team_member] = _override_membership()
    try:
        transport = httpx2.ASGITransport(app=app)
        async with httpx2.AsyncClient(transport=transport, base_url="http://test") as client:
            response = await client.post(
                f"/api/teams/{_TEAM_ID}/projects",
                json={
                    "source_ref": "arxiv:1234.5678",
                    "repository_url": repository_url,
                },
            )
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 422
    # The request-model validation rejects the URL before the handler runs, so
    # no Project (or any row) is created.
    assert session.added == []
    assert session.committed is False


@pytest.mark.anyio
async def test_submit_project_persist_failure_returns_500_and_rolls_back(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    launched: list[UUID] = []
    monkeypatch.setattr(
        projects,
        "launch_pipeline",
        lambda project_id, started_by_user_id: launched.append(project_id),
    )
    session = _FakeSession(commit_error=RuntimeError("database is down"))
    app.dependency_overrides[get_session] = _override_session(session)
    app.dependency_overrides[deps.require_team_member] = _override_membership()
    try:
        transport = httpx2.ASGITransport(app=app)
        async with httpx2.AsyncClient(transport=transport, base_url="http://test") as client:
            response = await client.post(
                f"/api/teams/{_TEAM_ID}/projects",
                json={"source_ref": "arxiv:1234.5678"},
            )
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 500
    assert response.json()["detail"] == "Failed to persist the project submission"
    # The transaction was rolled back and nothing was committed; the pipeline
    # was never launched, so no partial data or work is left behind.
    assert session.rolled_back is True
    assert session.committed is False
    assert launched == []


class _NoMembershipSession:
    """A fake async session whose membership lookup resolves no Membership.

    Lets the real :func:`app.deps.require_team_member` guard run end-to-end so
    the ``403`` non-member path is exercised: ``execute`` returns a result whose
    ``scalars().first()`` is ``None``.
    """

    class _Result:
        class _Scalars:
            def first(self) -> None:
                return None

        def scalars(self) -> _NoMembershipSession._Result._Scalars:
            return self._Scalars()

    async def execute(self, statement: Any) -> _NoMembershipSession._Result:
        return self._Result()


@pytest.mark.anyio
async def test_submit_project_non_member_returns_403() -> None:
    # Resolve a current user, but let the real team-member guard reject them
    # because the fake session resolves no Membership in the team.
    async def _current_user():
        return SimpleUser()

    session = _NoMembershipSession()
    app.dependency_overrides[get_session] = _override_session(session)  # type: ignore[arg-type]
    app.dependency_overrides[deps.get_current_user] = _current_user
    try:
        transport = httpx2.ASGITransport(app=app)
        async with httpx2.AsyncClient(transport=transport, base_url="http://test") as client:
            response = await client.post(
                f"/api/teams/{_TEAM_ID}/projects",
                json={"source_ref": "arxiv:1234.5678"},
            )
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 403
    assert response.json()["detail"] == "Not a member of this team"


class SimpleUser:
    """Minimal stand-in for the acting User passed to the team guard."""

    id: UUID = _USER_ID
