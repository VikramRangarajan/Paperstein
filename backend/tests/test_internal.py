"""Integration tests for the internal experiment-submission route.

Covers ``POST /api/internal/experiments`` without a live Postgres connection.
The :func:`app.db.get_session` dependency is overridden with a fake async session
that returns canned Project / Experiment rows keyed by the queried entity type,
and the :func:`app.pipeline.enqueue.enqueue_experiment_run` seam is substituted
with a recording stub so the success path can assert the run is enqueued exactly
once without starting any queue work. The matching-token success (``202``),
mismatched-token (``403``), undeclared-experiment (``403``), and unknown-project
(``404``) paths are driven in-process through httpx2's ASGI transport; the real
SQL and the real ExperimentQueue run in CI / a later task.
"""

from typing import Any
from uuid import UUID, uuid4

import httpx2
import pytest
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel.sql.expression import SelectOfScalar

from app.db import get_session
from app.main import app
from app.models import Experiment, ExperimentRun, Project, RunVariant
from app.routes import internal

_PROJECT_ID = UUID(int=1)
_EXPERIMENT_ID = UUID(int=2)
_TEAM_ID = UUID(int=3)
_PAPER_ID = UUID(int=4)
_USER_ID = UUID(int=5)
_RUN_ID = UUID(int=6)
_TOKEN = "project-1-agent-token"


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
    the Project and Experiment queries the route issues.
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


def _project(**overrides: Any) -> Project:
    """Build a canned Project with a minted agent token by default."""
    fields: dict[str, Any] = {
        "id": _PROJECT_ID,
        "name": "demo",
        "team_id": _TEAM_ID,
        "paper_id": _PAPER_ID,
        "created_by_user_id": _USER_ID,
        "project_metadata": {"agent_token": _TOKEN},
    }
    fields.update(overrides)
    return Project(**fields)


def _experiment(**overrides: Any) -> Experiment:
    """Build a canned Experiment declared for the Project by default."""
    fields: dict[str, Any] = {
        "id": _EXPERIMENT_ID,
        "project_id": _PROJECT_ID,
        "name": "table-1",
        "number": 1,
    }
    fields.update(overrides)
    return Experiment(**fields)


async def _submit(
    rows: dict[type, list[Any]],
    *,
    token: str | bytes,
    body: dict[str, Any] | None = None,
) -> httpx2.Response:
    """Drive ``POST /api/internal/experiments`` against a canned session.

    ``token`` is the raw ``X-Agent-Token`` header value. Passing ``bytes`` sends
    the header verbatim (Starlette then decodes it latin-1), which lets a test
    present a value that decodes to a non-ASCII ``str`` on the handler side.
    """
    session = _FakeSession(rows)
    app.dependency_overrides[get_session] = _override_session(session)
    payload = (
        body
        if body is not None
        else {
            "project_id": str(_PROJECT_ID),
            "experiment_id": str(_EXPERIMENT_ID),
        }
    )
    token_bytes = token.encode("latin-1") if isinstance(token, str) else token
    headers: list[tuple[bytes, bytes]] = [(b"X-Agent-Token", token_bytes)]
    try:
        transport = httpx2.ASGITransport(app=app)
        async with httpx2.AsyncClient(transport=transport, base_url="http://test") as client:
            return await client.post(
                "/api/internal/experiments",
                headers=headers,
                json=payload,
            )
    finally:
        app.dependency_overrides.clear()


@pytest.mark.anyio
async def test_matching_token_enqueues_declared_experiment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[UUID, str]] = []

    async def _record(
        experiment_id: UUID, variant: RunVariant, session: AsyncSession
    ) -> ExperimentRun:
        calls.append((experiment_id, variant))
        return ExperimentRun(
            id=_RUN_ID, experiment_id=experiment_id, variant=variant, status="queued"
        )

    monkeypatch.setattr(internal, "enqueue_experiment_run", _record)

    response = await _submit(
        {Project: [_project()], Experiment: [_experiment()]},
        token=_TOKEN,
        body={
            "project_id": str(_PROJECT_ID),
            "experiment_id": str(_EXPERIMENT_ID),
            "variant": "fixed",
        },
    )

    assert response.status_code == 202
    body = response.json()
    assert body["project_id"] == str(_PROJECT_ID)
    assert body["experiment_id"] == str(_EXPERIMENT_ID)
    assert body["variant"] == "fixed"
    assert body["run_id"] == str(_RUN_ID)
    # The declared experiment's run was enqueued exactly once, in the variant asked for.
    assert calls == [(_EXPERIMENT_ID, "fixed")]


@pytest.mark.anyio
async def test_mismatched_token_returns_403(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[UUID, str]] = []
    monkeypatch.setattr(
        internal,
        "enqueue_experiment_run",
        lambda *a: calls.append(a),  # type: ignore[arg-type]
    )

    response = await _submit(
        {Project: [_project()], Experiment: [_experiment()]},
        token="wrong-token",
    )

    assert response.status_code == 403
    assert response.json()["detail"] == "Agent token does not match the project"
    # No run is enqueued when the token does not match the project.
    assert calls == []


@pytest.mark.anyio
async def test_non_ascii_token_returns_403_not_500(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[UUID, str]] = []
    monkeypatch.setattr(
        internal,
        "enqueue_experiment_run",
        lambda *a: calls.append(a),  # type: ignore[arg-type]
    )

    # A presented token carrying a non-ASCII byte (0xFF) must still resolve to a
    # clean 403 rather than crashing the handler: Starlette decodes the header
    # latin-1, so the handler receives the non-ASCII ``str`` "agent-token-\xff",
    # and comparing two non-ASCII ``str`` with ``hmac.compare_digest`` raises
    # ``TypeError`` (an unhandled 500). The gate encodes both operands to bytes
    # before the constant-time compare, so this stays a 403.
    response = await _submit(
        {Project: [_project()], Experiment: [_experiment()]},
        token=b"agent-token-\xff",
    )

    assert response.status_code == 403
    assert response.json()["detail"] == "Agent token does not match the project"
    # No run is enqueued, and crucially no 500/TypeError escaped the handler.
    assert calls == []


@pytest.mark.anyio
async def test_project_without_minted_token_returns_403(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[UUID, str]] = []
    monkeypatch.setattr(
        internal,
        "enqueue_experiment_run",
        lambda *a: calls.append(a),  # type: ignore[arg-type]
    )

    # A Project whose metadata carries no (string) token matches no presented token.
    response = await _submit(
        {Project: [_project(project_metadata={"agent_token": 123})], Experiment: [_experiment()]},
        token=_TOKEN,
    )

    assert response.status_code == 403
    assert response.json()["detail"] == "Agent token does not match the project"
    assert calls == []


@pytest.mark.anyio
async def test_empty_minted_token_never_authorizes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[UUID, str]] = []
    monkeypatch.setattr(
        internal,
        "enqueue_experiment_run",
        lambda *a: calls.append(a),  # type: ignore[arg-type]
    )

    # A Project minted with an empty-string token must not be authorized by any
    # presented token: the gate stays fail-closed (expected token resolves to
    # None), so even an empty presented token does not bypass it.
    for presented in ("", "   ", _TOKEN):
        response = await _submit(
            {
                Project: [_project(project_metadata={"agent_token": ""})],
                Experiment: [_experiment()],
            },
            token=presented,
        )

        assert response.status_code == 403
        assert response.json()["detail"] == "Agent token does not match the project"

    # A whitespace-only minted token is treated the same way.
    response = await _submit(
        {Project: [_project(project_metadata={"agent_token": "   "})], Experiment: [_experiment()]},
        token="   ",
    )
    assert response.status_code == 403
    assert response.json()["detail"] == "Agent token does not match the project"

    # No run is ever enqueued when the minted token is empty/whitespace-only.
    assert calls == []


@pytest.mark.anyio
async def test_undeclared_experiment_returns_403(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[UUID, str]] = []
    monkeypatch.setattr(
        internal,
        "enqueue_experiment_run",
        lambda *a: calls.append(a),  # type: ignore[arg-type]
    )

    # Matching token, but the experiment is not declared for this project.
    response = await _submit(
        {Project: [_project()], Experiment: []},
        token=_TOKEN,
    )

    assert response.status_code == 403
    assert response.json()["detail"] == "Experiment is not declared for this project"
    assert calls == []


@pytest.mark.anyio
async def test_unknown_project_returns_404() -> None:
    response = await _submit(
        {Project: [], Experiment: []},
        token=_TOKEN,
        body={
            "project_id": str(uuid4()),
            "experiment_id": str(_EXPERIMENT_ID),
        },
    )

    assert response.status_code == 404
    assert response.json()["detail"] == "Project not found"
