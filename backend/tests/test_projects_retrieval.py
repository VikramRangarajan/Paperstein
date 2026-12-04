"""Integration tests for the Project retrieval routes.

Covers ``GET /api/projects/{project_id}`` and
``GET /api/teams/{team_id}/projects`` without a live Postgres connection. The
:func:`app.db.get_session` dependency is overridden with a fake async session
that returns canned Project/Repository_Reference/Fix_Record/Report rows for the
various query shapes, and :func:`app.deps.get_current_user` /
:func:`app.deps.require_team_member` are overridden to drive the member,
non-member-public, and non-member-private (``403``) access paths. The app is
driven in-process through httpx2's ASGI transport; the real SQL runs against the
Postgres service container in CI.
"""

from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import httpx2
import pytest
from sqlmodel.sql.expression import SelectOfScalar

from app import deps
from app.db import get_session
from app.main import app
from app.models import (
    Analysis_Result,
    Experiment,
    ExperimentRun,
    Fix_Record,
    Membership,
    Paper,
    Project,
    Project_Transcript,
    Report,
    Repository_Reference,
    Role,
    User,
)

_TEAM_ID = UUID(int=1)
_USER_ID = UUID(int=2)
_PROJECT_ID = UUID(int=3)
_PAPER_ID = UUID(int=4)


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


class _FakeResult:
    """A minimal stand-in for a SQLAlchemy ``Result``.

    Wraps a list of canned rows and exposes the ``scalars().first()`` /
    ``scalars().all()`` shape the routes use.
    """

    def __init__(self, rows: list[Any]) -> None:
        self._rows = rows

    def scalars(self) -> _FakeResult:
        return self

    def first(self) -> Any:
        return self._rows[0] if self._rows else None

    def all(self) -> list[Any]:
        return list(self._rows)


class _FakeSession:
    """A fake async session returning canned rows keyed by queried entity.

    ``rows`` maps a SQLModel entity type to the list of rows
    :meth:`execute` returns for a ``select`` of that entity, so a single session
    can answer the Project, Paper, Repository_Reference, Membership, Fix_Record,
    and Report queries the routes issue.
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


def _override_membership():
    """Build a ``require_team_member`` override yielding the acting Membership."""

    async def _dependency() -> Membership:
        return Membership(id=uuid4(), user_id=_USER_ID, team_id=_TEAM_ID, role="member")

    return _dependency


def _project(**overrides: Any) -> Project:
    """Build a canned Project with sensible defaults for retrieval tests."""
    fields: dict[str, Any] = {
        "id": _PROJECT_ID,
        "name": "demo",
        "team_id": _TEAM_ID,
        "paper_id": _PAPER_ID,
        "created_by_user_id": _USER_ID,
        "visibility": "private",
        "status": "submitted",
    }
    fields.update(overrides)
    return Project(**fields)


async def _get_project(rows: dict[type, list[Any]], override_user: bool = True) -> httpx2.Response:
    """Drive ``GET /api/projects/{project_id}`` against a canned session.

    When the caller does not pin a ``Membership`` row, the acting User is seeded
    as a member of the Project's team so the shape-focused tests exercise the
    member-read path; the access-control tests pass an explicit (possibly empty)
    ``Membership`` list to drive the member / non-member branches themselves.
    """
    if Membership not in rows:
        rows = {
            **rows,
            Membership: [Membership(id=uuid4(), user_id=_USER_ID, team_id=_TEAM_ID, role="member")],
        }
    session = _FakeSession(rows)
    app.dependency_overrides[get_session] = _override_session(session)
    if override_user:
        app.dependency_overrides[deps.get_current_user] = _override_current_user()
    try:
        transport = httpx2.ASGITransport(app=app)
        async with httpx2.AsyncClient(transport=transport, base_url="http://test") as client:
            return await client.get(f"/api/projects/{_PROJECT_ID}")
    finally:
        app.dependency_overrides.clear()


@pytest.mark.anyio
async def test_get_project_completed_with_fix_records() -> None:
    project = _project(status="completed", repo_url="https://github.com/octocat/Hello-World")
    paper = Paper(id=_PAPER_ID, source_ref="arxiv:1", repository_reference_id=None)
    fix = Fix_Record(project_id=_PROJECT_ID, category="dependencies", summary="pinned deps")
    response = await _get_project(
        {
            Project: [project],
            Paper: [paper],
            Fix_Record: [fix],
            Report: [],
        }
    )

    assert response.status_code == 200
    body = response.json()
    assert body["id"] == str(_PROJECT_ID)
    assert body["name"] == "demo"
    assert body["status"] == "completed"
    assert body["repo_url"] == "https://github.com/octocat/Hello-World"
    assert body["error_message"] is None
    assert body["rejection_reason"] is None
    assert body["report"] is None
    assert body["repository_reference"] is None
    assert len(body["fix_records"]) == 1
    assert body["fix_records"][0]["category"] == "dependencies"
    assert body["fix_records"][0]["summary"] == "pinned deps"


@pytest.mark.anyio
async def test_get_project_completed_with_empty_fix_records() -> None:
    project = _project(status="completed")
    paper = Paper(id=_PAPER_ID, source_ref="arxiv:1", repository_reference_id=None)
    response = await _get_project({Project: [project], Paper: [paper], Fix_Record: [], Report: []})

    assert response.status_code == 200
    assert response.json()["fix_records"] == []


@pytest.mark.anyio
async def test_get_project_failed_includes_error_message() -> None:
    project = _project(status="failed", error_message="agent timed out")
    paper = Paper(id=_PAPER_ID, source_ref="arxiv:1", repository_reference_id=None)
    response = await _get_project({Project: [project], Paper: [paper], Report: []})

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "failed"
    assert body["error_message"] == "agent timed out"
    # Fix records are only surfaced for a completed Project.
    assert body["fix_records"] is None


@pytest.mark.anyio
async def test_get_project_rejected_includes_rejection_reason() -> None:
    project = _project(status="rejected", rejection_reason="needs a GPU")
    paper = Paper(id=_PAPER_ID, source_ref="arxiv:1", repository_reference_id=None)
    response = await _get_project({Project: [project], Paper: [paper], Report: []})

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "rejected"
    assert body["rejection_reason"] == "needs a GPU"


@pytest.mark.anyio
async def test_get_project_includes_repository_reference() -> None:
    repo_id = uuid4()
    project = _project(status="running")
    paper = Paper(id=_PAPER_ID, source_ref="arxiv:1", repository_reference_id=repo_id)
    repository = Repository_Reference(
        id=repo_id,
        host_url="https://github.com/octocat/Hello-World",
        owner="octocat",
        name="Hello-World",
    )
    response = await _get_project(
        {
            Project: [project],
            Paper: [paper],
            Repository_Reference: [repository],
            Report: [],
        }
    )

    assert response.status_code == 200
    body = response.json()
    reference = body["repository_reference"]
    assert reference["id"] == str(repo_id)
    assert reference["owner"] == "octocat"
    assert reference["name"] == "Hello-World"
    assert reference["host_url"] == "https://github.com/octocat/Hello-World"


@pytest.mark.anyio
async def test_get_project_repository_reference_missing_row() -> None:
    # The Paper links a repository id, but the referenced row is absent.
    project = _project(status="running")
    paper = Paper(id=_PAPER_ID, source_ref="arxiv:1", repository_reference_id=uuid4())
    response = await _get_project(
        {Project: [project], Paper: [paper], Repository_Reference: [], Report: []}
    )

    assert response.status_code == 200
    assert response.json()["repository_reference"] is None


@pytest.mark.anyio
async def test_get_project_missing_paper_has_no_repository_reference() -> None:
    project = _project(status="running")
    response = await _get_project({Project: [project], Paper: [], Report: []})

    assert response.status_code == 200
    assert response.json()["repository_reference"] is None


@pytest.mark.anyio
async def test_get_project_includes_report() -> None:
    experiment_id = uuid4()
    project = _project(status="completed")
    paper = Paper(id=_PAPER_ID, source_ref="arxiv:1", repository_reference_id=None)
    report = Report(
        project_id=_PROJECT_ID,
        reproduced=[experiment_id],
        not_reproduced=[],
        repo_url="https://github.com/octocat/Hello-World",
        rejected_for_resources=False,
        rejection_reason=None,
        summary="all reproduced",
    )
    response = await _get_project(
        {Project: [project], Paper: [paper], Fix_Record: [], Report: [report]}
    )

    assert response.status_code == 200
    body = response.json()
    assert body["report"]["reproduced"] == [str(experiment_id)]
    assert body["report"]["not_reproduced"] == []
    assert body["report"]["repo_url"] == "https://github.com/octocat/Hello-World"
    assert body["report"]["rejected_for_resources"] is False
    assert body["report"]["summary"] == "all reproduced"


@pytest.mark.anyio
async def test_get_project_malformed_id_returns_400() -> None:
    app.dependency_overrides[deps.get_current_user] = _override_current_user()
    app.dependency_overrides[get_session] = _override_session(_FakeSession({}))
    try:
        transport = httpx2.ASGITransport(app=app)
        async with httpx2.AsyncClient(transport=transport, base_url="http://test") as client:
            response = await client.get("/api/projects/not-a-uuid")
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 400
    assert response.json()["detail"] == "Malformed project identifier"


@pytest.mark.anyio
async def test_get_project_unknown_id_returns_404() -> None:
    response = await _get_project({Project: [], Report: []})

    assert response.status_code == 404
    assert response.json()["detail"] == "Project not found"


@pytest.mark.anyio
async def test_get_private_project_non_member_returns_403() -> None:
    # A private project whose owning-team membership lookup resolves nothing.
    project = _project(visibility="private")
    response = await _get_project({Project: [project], Membership: [], Report: []})

    assert response.status_code == 403
    assert response.json()["detail"] == "Not a member of this project's team"


@pytest.mark.anyio
async def test_get_private_project_member_allowed() -> None:
    project = _project(visibility="private", status="running")
    paper = Paper(id=_PAPER_ID, source_ref="arxiv:1", repository_reference_id=None)
    membership = Membership(id=uuid4(), user_id=_USER_ID, team_id=_TEAM_ID, role="member")
    response = await _get_project(
        {Project: [project], Paper: [paper], Membership: [membership], Report: []}
    )

    assert response.status_code == 200
    assert response.json()["status"] == "running"
    assert response.json()["visibility"] == "private"


@pytest.mark.anyio
async def test_get_public_project_readable_by_non_member() -> None:
    # A public project is readable even with no Membership resolved.
    project = _project(visibility="public", status="submitted")
    paper = Paper(id=_PAPER_ID, source_ref="arxiv:1", repository_reference_id=None)
    response = await _get_project({Project: [project], Paper: [paper], Membership: [], Report: []})

    assert response.status_code == 200
    assert response.json()["status"] == "submitted"
    assert response.json()["visibility"] == "public"


def _membership(role: Role) -> Membership:
    return Membership(id=uuid4(), user_id=_USER_ID, team_id=_TEAM_ID, role=role)


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("memberships", "expected"),
    [([_membership("leader")], True), ([_membership("member")], False), ([], False)],
)
async def test_get_project_can_manage_only_for_the_team_leader(
    memberships: list[Membership], expected: bool
) -> None:
    project = _project(visibility="public")
    paper = Paper(id=_PAPER_ID, source_ref="arxiv:1", repository_reference_id=None)
    response = await _get_project(
        {Project: [project], Paper: [paper], Membership: memberships, Report: []}
    )

    assert response.status_code == 200
    assert response.json()["can_manage"] is expected


@pytest.mark.anyio
async def test_get_public_project_non_member_sees_results_not_operational_fields() -> None:
    # Results of a public project are public: a non-member sees them. Only the
    # team-private operational fields (activity, transcript_path) are withheld.
    repo_id = uuid4()
    project = _project(
        visibility="public",
        status="failed",
        repo_url="https://github.com/octocat/Hello-World",
        error_message="agent timed out",
        rejection_reason="needs a GPU",
        activity="running baseline",
        transcript_path="transcripts/p.md",
    )
    paper = Paper(id=_PAPER_ID, source_ref="arxiv:1", repository_reference_id=repo_id)
    repository = Repository_Reference(
        id=repo_id,
        host_url="https://github.com/octocat/Hello-World",
        owner="octocat",
        name="Hello-World",
    )
    fix = Fix_Record(project_id=_PROJECT_ID, category="dependencies", summary="pinned deps")
    report = Report(
        project_id=_PROJECT_ID,
        reproduced=[],
        not_reproduced=[],
        repo_url="https://github.com/octocat/Hello-World",
        rejected_for_resources=False,
        rejection_reason=None,
        summary="internal",
    )
    response = await _get_project(
        {
            Project: [project],
            Paper: [paper],
            Repository_Reference: [repository],
            Membership: [],
            Fix_Record: [fix],
            Report: [report],
        }
    )

    assert response.status_code == 200
    body = response.json()
    # Discovery-safe fields are present.
    assert body["id"] == str(_PROJECT_ID)
    assert body["status"] == "failed"
    assert body["repo_url"] == "https://github.com/octocat/Hello-World"
    assert body["repository_reference"]["owner"] == "octocat"
    # Results are visible to the non-member.
    assert body["error_message"] == "agent timed out"
    assert body["rejection_reason"] is None  # status is "failed", not "rejected"
    assert body["fix_records"] is None  # only when completed
    assert body["report"]["summary"] == "internal"
    # Team-private operational fields are withheld for a non-member.
    assert body["activity"] is None
    assert body["transcript_path"] is None


@pytest.mark.anyio
async def test_get_project_member_sees_activity_and_transcript_path() -> None:
    project = _project(
        status="running",
        activity="cloning the repository",
        transcript_path="/tmp/transcripts/abc.md",
    )
    paper = Paper(id=_PAPER_ID, source_ref="arxiv:1", repository_reference_id=None)
    response = await _get_project({Project: [project], Paper: [paper], Report: []})

    assert response.status_code == 200
    body = response.json()
    assert body["activity"] == "cloning the repository"
    assert body["transcript_path"] == "/tmp/transcripts/abc.md"


@pytest.mark.anyio
async def test_get_project_without_activity_returns_nulls() -> None:
    project = _project(status="submitted")
    paper = Paper(id=_PAPER_ID, source_ref="arxiv:1", repository_reference_id=None)
    response = await _get_project({Project: [project], Paper: [paper], Report: []})

    body = response.json()
    assert body["activity"] is None
    assert body["transcript_path"] is None


@pytest.mark.anyio
async def test_get_public_project_member_receives_full_detail() -> None:
    # A member of the owning team reading a public project gets the full detail,
    # exactly as a private-project member would.
    project = _project(
        visibility="public",
        status="failed",
        repo_url="https://github.com/octocat/Hello-World",
        error_message="agent timed out",
    )
    paper = Paper(id=_PAPER_ID, source_ref="arxiv:1", repository_reference_id=None)
    membership = Membership(id=uuid4(), user_id=_USER_ID, team_id=_TEAM_ID, role="member")
    response = await _get_project(
        {Project: [project], Paper: [paper], Membership: [membership], Report: []}
    )

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "failed"
    assert body["repo_url"] == "https://github.com/octocat/Hello-World"
    assert body["error_message"] == "agent timed out"


@pytest.mark.anyio
async def test_list_team_projects_returns_summaries() -> None:
    projects = [
        _project(id=UUID(int=10), status="submitted"),
        _project(id=UUID(int=11), status="completed"),
    ]
    session = _FakeSession({Project: projects})
    app.dependency_overrides[get_session] = _override_session(session)
    app.dependency_overrides[deps.require_team_member] = _override_membership()
    try:
        transport = httpx2.ASGITransport(app=app)
        async with httpx2.AsyncClient(transport=transport, base_url="http://test") as client:
            response = await client.get(f"/api/teams/{_TEAM_ID}/projects")
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 200
    body = response.json()
    assert len(body) == 2
    assert {entry["id"] for entry in body} == {str(UUID(int=10)), str(UUID(int=11))}
    assert {entry["status"] for entry in body} == {"submitted", "completed"}


@pytest.mark.anyio
async def test_list_team_projects_empty_collection() -> None:
    session = _FakeSession({Project: []})
    app.dependency_overrides[get_session] = _override_session(session)
    app.dependency_overrides[deps.require_team_member] = _override_membership()
    try:
        transport = httpx2.ASGITransport(app=app)
        async with httpx2.AsyncClient(transport=transport, base_url="http://test") as client:
            response = await client.get(f"/api/teams/{_TEAM_ID}/projects")
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 200
    assert response.json() == []


_EXP_A = UUID(int=11)
_EXP_B = UUID(int=12)
_EXP_C = UUID(int=13)


@pytest.mark.anyio
async def test_get_project_member_gets_results_fields() -> None:
    project = _project(status="completed")
    paper = Paper(id=_PAPER_ID, source_ref="arxiv:2401.1", repository_reference_id=None)
    analysis = Analysis_Result(project_id=_PROJECT_ID, content={"goal": "x"})
    # Unsorted on purpose: number then name decides the order.
    exps = [
        Experiment(
            id=_EXP_B, project_id=_PROJECT_ID, name="b", number=2, paper_metrics={"acc": 0.9}
        ),
        Experiment(id=_EXP_C, project_id=_PROJECT_ID, name="a", number=2),
        Experiment(
            id=_EXP_A, project_id=_PROJECT_ID, name="z", number=1, hyperparameters={"lr": 0.1}
        ),
    ]
    report = Report(
        project_id=_PROJECT_ID,
        reproduced=[_EXP_A],
        not_reproduced=[_EXP_B],
        summary="s",
    )
    response = await _get_project(
        {
            Project: [project],
            Paper: [paper],
            Analysis_Result: [analysis],
            Experiment: exps,
            Fix_Record: [],
            Report: [report],
        }
    )

    body = response.json()
    assert body["paper_source_ref"] == "arxiv:2401.1"
    assert body["analysis"] == {"goal": "x"}
    assert [(e["name"], e["number"]) for e in body["experiments"]] == [("z", 1), ("a", 2), ("b", 2)]
    assert [e["reproduced"] for e in body["experiments"]] == [True, None, False]
    first = body["experiments"][0]
    assert first["id"] == str(_EXP_A)
    assert first["hyperparameters"] == {"lr": 0.1}
    assert first["config_found"] is False
    assert first["paper_metrics"] == {}
    assert first["runs"] == []
    assert body["experiments"][2]["paper_metrics"] == {"acc": 0.9}


@pytest.mark.anyio
async def test_get_project_experiment_runs_ordered_by_created_at() -> None:
    project = _project(status="completed")
    paper = Paper(id=_PAPER_ID, source_ref="arxiv:1", repository_reference_id=None)
    experiment = Experiment(id=_EXP_A, project_id=_PROJECT_ID, name="e", number=1)
    early = datetime(2026, 1, 1, tzinfo=UTC)
    late = datetime(2026, 1, 2, tzinfo=UTC)
    runs = [
        ExperimentRun(
            experiment_id=_EXP_A,
            variant="fixed",
            status="succeeded",
            metrics={"acc": 0.9},
            created_at=late,
            finished_at=late,
        ),
        ExperimentRun(experiment_id=_EXP_A, variant="baseline", status="failed", created_at=early),
    ]
    response = await _get_project(
        {
            Project: [project],
            Paper: [paper],
            Experiment: [experiment],
            ExperimentRun: runs,
            Fix_Record: [],
            Report: [],
        }
    )

    body = response.json()
    assert body["analysis"] is None
    experiment_body = body["experiments"][0]
    assert experiment_body["reproduced"] is None
    got = experiment_body["runs"]
    assert [r["variant"] for r in got] == ["baseline", "fixed"]
    assert got[0]["finished_at"] is None
    assert got[1]["metrics"] == {"acc": 0.9}
    assert got[1]["status"] == "succeeded"
    assert got[1]["finished_at"].startswith("2026-01-02")


@pytest.mark.anyio
async def test_get_project_missing_paper_gives_empty_source_ref() -> None:
    response = await _get_project({Project: [_project()], Paper: [], Report: []})
    assert response.json()["paper_source_ref"] == ""


@pytest.mark.anyio
async def test_get_project_public_non_member_gets_results_fields() -> None:
    exp = Experiment(
        project_id=_PROJECT_ID, name="e", number=1, paper_metrics={"acc": 0.9}, config_found=True
    )
    run = ExperimentRun(
        experiment_id=exp.id, variant="baseline", status="succeeded", metrics={"acc": 0.8}
    )
    project = _project(
        visibility="public", status="completed", activity="busy", transcript_path="/t.md"
    )
    paper = Paper(id=_PAPER_ID, source_ref="arxiv:1", repository_reference_id=None)
    report = Report(
        project_id=_PROJECT_ID,
        reproduced=[exp.id],
        not_reproduced=[],
        repo_url="https://github.com/o/r",
        rejected_for_resources=False,
        rejection_reason=None,
        summary="s",
    )
    fix = Fix_Record(project_id=_PROJECT_ID, category="dependencies", summary="pinned")
    response = await _get_project(
        {
            Project: [project],
            Paper: [paper],
            Membership: [],
            Analysis_Result: [Analysis_Result(project_id=_PROJECT_ID, content={"a": 1})],
            Experiment: [exp],
            ExperimentRun: [run],
            Report: [report],
            Fix_Record: [fix],
        }
    )
    body = response.json()
    assert body["paper_source_ref"] == "arxiv:1"
    assert body["analysis"] == {"a": 1}
    assert body["experiments"][0]["paper_metrics"] == {"acc": 0.9}
    assert body["experiments"][0]["reproduced"] is True
    assert body["experiments"][0]["runs"][0]["metrics"] == {"acc": 0.8}
    assert body["fix_records"][0]["summary"] == "pinned"
    assert body["report"]["summary"] == "s"
    assert body["activity"] is None
    assert body["transcript_path"] is None


async def _get_transcript(rows: dict[type, list[Any]], project_id: str = str(_PROJECT_ID)):
    if Membership not in rows:
        rows = {
            **rows,
            Membership: [Membership(id=uuid4(), user_id=_USER_ID, team_id=_TEAM_ID, role="member")],
        }
    app.dependency_overrides[get_session] = _override_session(_FakeSession(rows))
    app.dependency_overrides[deps.get_current_user] = _override_current_user()
    try:
        transport = httpx2.ASGITransport(app=app)
        async with httpx2.AsyncClient(transport=transport, base_url="http://test") as client:
            return await client.get(f"/api/projects/{project_id}/transcript")
    finally:
        app.dependency_overrides.clear()


@pytest.mark.anyio
async def test_transcript_returns_whole_small_file(tmp_path: Path) -> None:
    path = tmp_path / "t.md"
    path.write_text("hello \u2603", encoding="utf-8")
    response = await _get_transcript({Project: [_project(transcript_path=str(path))]})
    assert response.status_code == 200
    assert response.json() == {"path": str(path), "content": "hello \u2603", "truncated": False}


@pytest.mark.anyio
async def test_transcript_truncates_to_last_200000_bytes(tmp_path: Path) -> None:
    path = tmp_path / "t.md"
    path.write_bytes(b"a" * 50 + b"b" * 200_000)
    response = await _get_transcript({Project: [_project(transcript_path=str(path))]})
    body = response.json()
    assert body["truncated"] is True
    assert body["content"] == "b" * 200_000


@pytest.mark.anyio
async def test_transcript_exactly_at_limit_is_not_truncated(tmp_path: Path) -> None:
    path = tmp_path / "t.md"
    path.write_bytes(b"c" * 200_000)
    response = await _get_transcript({Project: [_project(transcript_path=str(path))]})
    assert response.json()["truncated"] is False


@pytest.mark.anyio
async def test_transcript_invalid_utf8_is_replaced(tmp_path: Path) -> None:
    path = tmp_path / "t.md"
    path.write_bytes(b"ok\xff")
    response = await _get_transcript({Project: [_project(transcript_path=str(path))]})
    assert response.json()["content"] == "ok\ufffd"


@pytest.mark.anyio
async def test_transcript_without_path_is_404() -> None:
    response = await _get_transcript({Project: [_project()]})
    assert response.status_code == 404
    assert response.json()["detail"] == "This project has no transcript"


@pytest.mark.anyio
async def test_transcript_missing_file_is_404(tmp_path: Path) -> None:
    project = _project(transcript_path=str(tmp_path / "gone.md"))
    response = await _get_transcript({Project: [project]})
    assert response.status_code == 404
    assert response.json()["detail"] == "The transcript file is missing"


@pytest.mark.anyio
async def test_transcript_non_member_is_403_even_when_public(tmp_path: Path) -> None:
    path = tmp_path / "t.md"
    path.write_text("secret")
    project = _project(visibility="public", transcript_path=str(path))
    response = await _get_transcript({Project: [project], Membership: []})
    assert response.status_code == 403


@pytest.mark.anyio
async def test_transcript_unknown_project_is_404() -> None:
    response = await _get_transcript({Project: []})
    assert response.status_code == 404


@pytest.mark.anyio
async def test_transcript_malformed_id_is_400() -> None:
    response = await _get_transcript({}, project_id="not-a-uuid")
    assert response.status_code == 400


@pytest.mark.anyio
async def test_transcript_prefers_the_stored_copy_over_the_file(tmp_path: Path) -> None:
    path = tmp_path / "t.md"
    path.write_text("from the file", encoding="utf-8")
    stored = Project_Transcript(project_id=_PROJECT_ID, content="from the database")
    response = await _get_transcript(
        {Project: [_project(transcript_path=str(path))], Project_Transcript: [stored]}
    )
    assert response.json() == {
        "path": str(path),
        "content": "from the database",
        "truncated": False,
    }


@pytest.mark.anyio
async def test_stored_transcript_works_without_a_path_and_is_truncated() -> None:
    stored = Project_Transcript(project_id=_PROJECT_ID, content="a" * 50 + "b" * 200_000)
    response = await _get_transcript({Project: [_project()], Project_Transcript: [stored]})
    body = response.json()
    assert body["path"] == f"transcripts/{_PROJECT_ID}.md"
    assert body["truncated"] is True
    assert body["content"] == "b" * 200_000


@pytest.mark.anyio
async def test_stored_transcript_is_still_members_only() -> None:
    stored = Project_Transcript(project_id=_PROJECT_ID, content="secret")
    project = _project(visibility="public")
    response = await _get_transcript(
        {Project: [project], Project_Transcript: [stored], Membership: []}
    )
    assert response.status_code == 403
