"""Tests for the in-process MCP server tools and the shared agent-token gate.

The six agent-facing MCP tools (:mod:`app.mcp_server`) are driven **directly**
as the underlying async functions — the ``@mcp.tool`` decorator leaves the
module-level names as plain coroutines — with :func:`app.db.get_session_factory`
monkeypatched to an in-memory :class:`~tests.e2e_support.FakeSessionFactory` over
a shared :class:`~tests.e2e_support.Store`, mirroring how the orchestrator/queue
tests run DB-free (there is no local Postgres). Every tool's happy path and its
failure paths (unknown project, wrong token, cross-project experiment/run,
illegal ``write_report`` transition, bad fix summary) are covered here.

The shared gate :func:`app.agent_auth.authenticate_agent` — extracted so the
internal route and every MCP tool authorize identically — is tested directly for
its three outcomes (match, unknown project, token mismatch) plus the
blank/non-string minted-token fail-closed cases.

A final pair of tests drives the real ASGI app end to end: one asserts the MCP
app is actually mounted and reachable at ``/mcp`` under the composed lifespan,
and that the composed lifespan starts BOTH our pipeline seams (the queue /
embedding / edge / worker-pool registrations) AND the MCP session manager (a tool
call over the streamable-HTTP transport succeeds, which only works when the
session manager started).
"""

from __future__ import annotations

import json
from collections.abc import AsyncGenerator, Generator
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import httpx2
import pytest
from fastmcp.exceptions import ToolError

from app import db
from app import main as main_module
from app.agent_auth import AgentAuthError, authenticate_agent, resolve_project_token
from app.db import get_session
from app.main import app, create_app, lifespan
from app.mcp_server import (
    declare_experiment,
    get_experiment_result,
    record_fix,
    set_activity,
    submit_experiment,
    write_analysis,
    write_report,
)
from app.models import Experiment, ExperimentRun, Paper, Project, Team
from app.pipeline import providers
from app.pipeline.queue import ExperimentQueue
from tests.e2e_support import FakeSession, FakeSessionFactory, Store

_TOKEN = "project-agent-token"


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture
def store(monkeypatch: pytest.MonkeyPatch) -> Store:
    """Build a shared in-memory store and point the session factory at it.

    The MCP tools open their own session through :func:`app.db.get_session_factory`
    (they run outside any request), so pointing that seam at a
    :class:`FakeSessionFactory` over this store lets the tools run DB-free while
    a test asserts against the persisted rows.
    """
    store = Store()
    factory = FakeSessionFactory(store)
    monkeypatch.setattr(db, "get_session_factory", lambda: factory)
    return store


def _seed_project(store: Store, *, token: object = _TOKEN, status: str = "submitted") -> Project:
    """Persist a Project (with a minted agent token) and its Paper into the store."""
    paper = Paper(source_ref="arxiv:1234.5678")
    project = Project(
        name="demo",
        team_id=uuid4(),
        paper_id=paper.id,
        created_by_user_id=uuid4(),
        status=status,  # type: ignore[arg-type]
        project_metadata={"agent_token": token},
    )
    store.papers[paper.id] = paper
    store.projects[project.id] = project
    return project


# --------------------------------------------------------------------------- #
# Shared agent-token gate (app.agent_auth)                                    #
# --------------------------------------------------------------------------- #


@pytest.mark.anyio
async def test_authenticate_agent_returns_project_on_match(store: Store) -> None:
    project = _seed_project(store)
    async with db.get_session_factory()() as session:
        resolved = await authenticate_agent(project.id, _TOKEN, session)
    assert resolved.id == project.id


@pytest.mark.anyio
async def test_authenticate_agent_unknown_project_is_not_found(store: Store) -> None:
    async with db.get_session_factory()() as session:
        with pytest.raises(AgentAuthError) as excinfo:
            await authenticate_agent(uuid4(), _TOKEN, session)
    assert excinfo.value.not_found is True
    assert excinfo.value.detail == "Project not found"


@pytest.mark.anyio
async def test_authenticate_agent_wrong_token_is_forbidden(store: Store) -> None:
    project = _seed_project(store)
    async with db.get_session_factory()() as session:
        with pytest.raises(AgentAuthError) as excinfo:
            await authenticate_agent(project.id, "wrong-token", session)
    assert excinfo.value.not_found is False
    assert excinfo.value.detail == "Agent token does not match the project"


def test_resolve_project_token_blank_and_non_string_are_none() -> None:
    assert resolve_project_token(_project_with_token("")) is None
    assert resolve_project_token(_project_with_token("   ")) is None
    assert resolve_project_token(_project_with_token(123)) is None
    assert resolve_project_token(_project_with_token({})) is None
    assert resolve_project_token(_project_with_token(_TOKEN)) == _TOKEN


def _project_with_token(token: object) -> Project:
    """Build an unsaved Project carrying ``token`` under ``agent_token``."""
    metadata = {"agent_token": token} if token != {} else {}
    return Project(
        name="demo",
        team_id=uuid4(),
        paper_id=uuid4(),
        created_by_user_id=uuid4(),
        project_metadata=metadata,
    )


# --------------------------------------------------------------------------- #
# declare_experiment                                                          #
# --------------------------------------------------------------------------- #


@pytest.mark.anyio
async def test_declare_experiment_persists_and_returns_id(store: Store) -> None:
    project = _seed_project(store)
    experiment_id = await declare_experiment(
        agent_token=_TOKEN,
        project_id=project.id,
        name="table-1",
        number=1,
        hyperparameters={"lr": 0.01},
    )
    assert isinstance(experiment_id, UUID)
    stored = store.experiments[experiment_id]
    assert stored.project_id == project.id
    assert stored.name == "table-1"
    assert stored.number == 1
    assert stored.hyperparameters == {"lr": 0.01}
    # config_found defaults to True since the agent is declaring a runnable experiment.
    assert stored.config_found is True
    # paper_metrics is optional and defaults to an empty map.
    assert stored.paper_metrics == {}


@pytest.mark.anyio
async def test_declare_experiment_persists_paper_metrics(store: Store) -> None:
    project = _seed_project(store)
    experiment_id = await declare_experiment(
        agent_token=_TOKEN,
        project_id=project.id,
        name="table-1",
        number=1,
        hyperparameters={},
        paper_metrics={"accuracy": 0.915},
    )
    assert store.experiments[experiment_id].paper_metrics == {"accuracy": 0.915}


@pytest.mark.anyio
async def test_declare_experiment_respects_config_found_override(store: Store) -> None:
    project = _seed_project(store)
    experiment_id = await declare_experiment(
        agent_token=_TOKEN,
        project_id=project.id,
        name="table-2",
        number=2,
        hyperparameters={},
        config_found=False,
    )
    assert store.experiments[experiment_id].config_found is False


@pytest.mark.anyio
async def test_declare_experiment_unknown_project_raises(store: Store) -> None:
    with pytest.raises(ToolError, match="Project not found"):
        await declare_experiment(
            agent_token=_TOKEN,
            project_id=uuid4(),
            name="x",
            number=1,
            hyperparameters={},
        )
    assert store.experiments == {}


@pytest.mark.anyio
async def test_declare_experiment_wrong_token_raises(store: Store) -> None:
    project = _seed_project(store)
    with pytest.raises(ToolError, match="Agent token does not match the project"):
        await declare_experiment(
            agent_token="wrong",
            project_id=project.id,
            name="x",
            number=1,
            hyperparameters={},
        )
    assert store.experiments == {}


# --------------------------------------------------------------------------- #
# submit_experiment                                                           #
# --------------------------------------------------------------------------- #


@pytest.fixture
def enqueue_queue() -> Generator[ExperimentQueue]:
    """Register a real ExperimentQueue bound to the fake factory for enqueues.

    :func:`app.pipeline.enqueue.enqueue_experiment_run` hands the created run to
    the registered queue; register a non-started queue (its ``enqueue`` only puts
    the id on the internal asyncio queue, never executing it) so ``submit_experiment``
    can enqueue without spinning up the consumer, and reset providers on teardown.
    """
    queue = ExperimentQueue(session_factory=db.get_session_factory)
    providers.use_experiment_queue(queue)
    yield queue
    providers.reset_providers()


@pytest.mark.anyio
async def test_submit_experiment_enqueues_run_with_run_spec(
    store: Store, enqueue_queue: ExperimentQueue
) -> None:
    project = _seed_project(store)
    experiment = Experiment(project_id=project.id, name="e", number=1, config_found=True)
    store.experiments[experiment.id] = experiment

    run_id = await submit_experiment(
        agent_token=_TOKEN,
        project_id=project.id,
        experiment_id=experiment.id,
        variant="baseline",
        setup=["pip install -r requirements.txt"],
        run=["python train.py"],
        metrics_path="out/metrics.json",
    )

    assert isinstance(run_id, UUID)
    stored = store.runs[run_id]
    assert stored.experiment_id == experiment.id
    assert stored.variant == "baseline"
    assert stored.status == "queued"
    # The agent-owned workload is serialized onto the run_spec JSONB column.
    assert stored.run_spec == {
        "setup": ["pip install -r requirements.txt"],
        "run": ["python train.py"],
        "metrics_path": "out/metrics.json",
    }
    # The run id was handed to the queue exactly once.
    assert enqueue_queue._queue.qsize() == 1


@pytest.mark.anyio
async def test_submit_experiment_experiment_not_in_project_raises(
    store: Store, enqueue_queue: ExperimentQueue
) -> None:
    project = _seed_project(store)
    # An Experiment owned by a *different* project must be invisible here.
    other = Experiment(project_id=uuid4(), name="other", number=1)
    store.experiments[other.id] = other

    with pytest.raises(ToolError, match="Experiment is not declared for this project"):
        await submit_experiment(
            agent_token=_TOKEN,
            project_id=project.id,
            experiment_id=other.id,
            variant="baseline",
            setup=[],
            run=["python train.py"],
            metrics_path="metrics.json",
        )
    assert store.runs == {}
    assert enqueue_queue._queue.qsize() == 0


@pytest.mark.anyio
async def test_submit_experiment_wrong_token_raises(
    store: Store, enqueue_queue: ExperimentQueue
) -> None:
    project = _seed_project(store)
    experiment = Experiment(project_id=project.id, name="e", number=1)
    store.experiments[experiment.id] = experiment
    with pytest.raises(ToolError, match="Agent token does not match the project"):
        await submit_experiment(
            agent_token="wrong",
            project_id=project.id,
            experiment_id=experiment.id,
            variant="fixed",
            setup=[],
            run=["python train.py"],
            metrics_path="metrics.json",
        )
    assert store.runs == {}


# --------------------------------------------------------------------------- #
# get_experiment_result                                                       #
# --------------------------------------------------------------------------- #


@pytest.mark.anyio
async def test_get_experiment_result_returns_status_metrics_and_log(
    store: Store, tmp_path: Path
) -> None:
    project = _seed_project(store)
    experiment = Experiment(project_id=project.id, name="e", number=1)
    store.experiments[experiment.id] = experiment
    log_file = tmp_path / "run.log"
    log_file.write_text("line one\nline two\nline three\n", encoding="utf-8")
    run = ExperimentRun(
        experiment_id=experiment.id,
        variant="fixed",
        status="succeeded",
        metrics={"accuracy": 0.9},
        artifact_ref=str(log_file),
    )
    store.runs[run.id] = run

    result = await get_experiment_result(agent_token=_TOKEN, project_id=project.id, run_id=run.id)
    assert result["status"] == "succeeded"
    assert result["metrics"] == {"accuracy": 0.9}
    assert result["log_path"] == str(log_file)
    # Only a short tail travels inline — the last lines of the on-disk log.
    assert result["log_tail"] == "line one\nline two\nline three"


@pytest.mark.anyio
async def test_get_experiment_result_missing_log_file_tail_is_none(store: Store) -> None:
    project = _seed_project(store)
    experiment = Experiment(project_id=project.id, name="e", number=1)
    store.experiments[experiment.id] = experiment
    run = ExperimentRun(
        experiment_id=experiment.id,
        variant="baseline",
        status="running",
        artifact_ref="/nonexistent/path/run.log",
    )
    store.runs[run.id] = run

    result = await get_experiment_result(agent_token=_TOKEN, project_id=project.id, run_id=run.id)
    assert result["status"] == "running"
    assert result["log_path"] == "/nonexistent/path/run.log"
    # An unreadable/missing log file yields no tail rather than raising.
    assert result["log_tail"] is None


@pytest.mark.anyio
async def test_get_experiment_result_no_artifact_ref_log_tail_is_none(store: Store) -> None:
    project = _seed_project(store)
    experiment = Experiment(project_id=project.id, name="e", number=1)
    store.experiments[experiment.id] = experiment
    run = ExperimentRun(experiment_id=experiment.id, variant="baseline", status="queued")
    store.runs[run.id] = run

    result = await get_experiment_result(agent_token=_TOKEN, project_id=project.id, run_id=run.id)
    assert result["log_path"] is None
    assert result["log_tail"] is None


@pytest.mark.anyio
async def test_get_experiment_result_unknown_run_raises(store: Store) -> None:
    project = _seed_project(store)
    with pytest.raises(ToolError, match="Run does not belong to this project"):
        await get_experiment_result(agent_token=_TOKEN, project_id=project.id, run_id=uuid4())


@pytest.mark.anyio
async def test_get_experiment_result_run_in_other_project_raises(store: Store) -> None:
    project = _seed_project(store)
    # A run whose experiment belongs to another project must be invisible.
    other_experiment = Experiment(project_id=uuid4(), name="other", number=1)
    store.experiments[other_experiment.id] = other_experiment
    run = ExperimentRun(experiment_id=other_experiment.id, variant="baseline", status="succeeded")
    store.runs[run.id] = run

    with pytest.raises(ToolError, match="Run does not belong to this project"):
        await get_experiment_result(agent_token=_TOKEN, project_id=project.id, run_id=run.id)


@pytest.mark.anyio
async def test_get_experiment_result_run_with_missing_experiment_raises(store: Store) -> None:
    project = _seed_project(store)
    # A run pointing at an experiment row that no longer resolves is invisible.
    run = ExperimentRun(experiment_id=uuid4(), variant="baseline", status="succeeded")
    store.runs[run.id] = run

    with pytest.raises(ToolError, match="Run does not belong to this project"):
        await get_experiment_result(agent_token=_TOKEN, project_id=project.id, run_id=run.id)


# --------------------------------------------------------------------------- #
# write_analysis                                                              #
# --------------------------------------------------------------------------- #


@pytest.mark.anyio
async def test_write_analysis_persists_content(store: Store) -> None:
    project = _seed_project(store)
    await write_analysis(
        agent_token=_TOKEN, project_id=project.id, content={"title": "Demo", "experiments": 1}
    )
    assert len(store.analyses) == 1
    assert store.analyses[0].project_id == project.id
    assert store.analyses[0].content == {"title": "Demo", "experiments": 1}


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("content", "expected"),
    [
        ({"title": "  Bag of Tricks "}, "Bag of Tricks"),
        ({"paper_title": "Other"}, "Other"),
        ({"title": "  ", "paper_title": "Fallback"}, "Fallback"),
        ({"title": 3}, None),
        ({}, None),
    ],
)
async def test_write_analysis_stores_paper_title(
    store: Store, content: dict[str, object], expected: str | None
) -> None:
    project = _seed_project(store)
    await write_analysis(agent_token=_TOKEN, project_id=project.id, content=content)
    assert store.papers[project.paper_id].extracted_metadata.get("title") == expected


@pytest.mark.anyio
async def test_write_analysis_keeps_existing_title(store: Store) -> None:
    project = _seed_project(store)
    store.papers[project.paper_id].extracted_metadata = {"title": "Original", "x": 1}
    await write_analysis(agent_token=_TOKEN, project_id=project.id, content={"title": "New"})
    assert store.papers[project.paper_id].extracted_metadata == {"title": "Original", "x": 1}


@pytest.mark.anyio
async def test_write_analysis_fills_blank_title_and_keeps_other_metadata(store: Store) -> None:
    project = _seed_project(store)
    store.papers[project.paper_id].extracted_metadata = {"title": "", "x": 1}
    await write_analysis(agent_token=_TOKEN, project_id=project.id, content={"title": "New"})
    assert store.papers[project.paper_id].extracted_metadata == {"title": "New", "x": 1}


@pytest.mark.anyio
async def test_write_analysis_wrong_token_raises(store: Store) -> None:
    project = _seed_project(store)
    with pytest.raises(ToolError, match="Agent token does not match the project"):
        await write_analysis(agent_token="wrong", project_id=project.id, content={})
    assert store.analyses == []


# --------------------------------------------------------------------------- #
# record_fix                                                                  #
# --------------------------------------------------------------------------- #


@pytest.mark.anyio
async def test_record_fix_persists(store: Store) -> None:
    project = _seed_project(store)
    await record_fix(
        agent_token=_TOKEN,
        project_id=project.id,
        category="dependencies",
        summary="Pinned numpy.",
    )
    assert len(store.fix_records) == 1
    assert store.fix_records[0].project_id == project.id
    assert store.fix_records[0].category == "dependencies"
    assert store.fix_records[0].summary == "Pinned numpy."


@pytest.mark.anyio
async def test_record_fix_empty_summary_raises(store: Store) -> None:
    project = _seed_project(store)
    with pytest.raises(ToolError, match="non-empty"):
        await record_fix(
            agent_token=_TOKEN, project_id=project.id, category="structure", summary="   "
        )
    assert store.fix_records == []


@pytest.mark.anyio
async def test_record_fix_too_long_summary_raises(store: Store) -> None:
    project = _seed_project(store)
    with pytest.raises(ToolError, match="at most 500 characters"):
        await record_fix(
            agent_token=_TOKEN,
            project_id=project.id,
            category="documentation",
            summary="x" * 501,
        )
    assert store.fix_records == []


@pytest.mark.anyio
async def test_record_fix_wrong_token_raises(store: Store) -> None:
    project = _seed_project(store)
    with pytest.raises(ToolError, match="Agent token does not match the project"):
        await record_fix(
            agent_token="wrong", project_id=project.id, category="entry_point", summary="ok"
        )
    assert store.fix_records == []


# --------------------------------------------------------------------------- #
# write_report                                                                #
# --------------------------------------------------------------------------- #


@pytest.mark.anyio
async def test_write_report_completed_from_running(store: Store) -> None:
    project = _seed_project(store, status="running")
    project.repo_url = "https://github.com/acme/demo"
    experiment = Experiment(project_id=project.id, name="e", number=1)
    store.experiments[experiment.id] = experiment

    await write_report(
        agent_token=_TOKEN,
        project_id=project.id,
        reproduced=[experiment.id],
        not_reproduced=[],
        summary="All reproduced.",
    )

    # The Project reached the completed terminal and one Report was persisted.
    assert store.projects[project.id].status == "completed"
    assert len(store.reports) == 1
    report = next(iter(store.reports.values()))
    assert report.reproduced == [experiment.id]
    assert report.not_reproduced == []
    assert report.rejected_for_resources is False
    assert report.repo_url == "https://github.com/acme/demo"


@pytest.mark.anyio
async def test_write_report_records_the_pushed_repo_url(store: Store) -> None:
    project = _seed_project(store, status="running")
    url = "https://github.com/Paperstein/demo/tree/paperstein/abc"

    await write_report(
        agent_token=_TOKEN,
        project_id=project.id,
        reproduced=[],
        not_reproduced=[],
        summary="Done.",
        repo_url=url,
    )

    assert store.projects[project.id].repo_url == url
    assert next(iter(store.reports.values())).repo_url == url


@pytest.mark.anyio
async def test_write_report_rejects_a_non_github_repo_url(store: Store) -> None:
    project = _seed_project(store, status="running")
    with pytest.raises(ToolError, match="repo_url must start with"):
        await write_report(
            agent_token=_TOKEN,
            project_id=project.id,
            reproduced=[],
            not_reproduced=[],
            summary="Done.",
            repo_url="file:///etc/passwd",
        )
    assert store.projects[project.id].status == "running"


@pytest.mark.anyio
async def test_write_report_rejected_from_running(store: Store) -> None:
    project = _seed_project(store, status="running")
    reason = "Experiments require a GPU; too heavy for the CPU-only demo."

    await write_report(
        agent_token=_TOKEN,
        project_id=project.id,
        reproduced=[],
        not_reproduced=[],
        summary="Rejected.",
        rejected_for_resources=True,
        rejection_reason=reason,
    )

    assert store.projects[project.id].status == "rejected"
    assert len(store.reports) == 1
    report = next(iter(store.reports.values()))
    assert report.rejected_for_resources is True
    assert report.rejection_reason == reason


@pytest.mark.anyio
async def test_write_report_illegal_transition_raises_and_preserves_state(store: Store) -> None:
    # A freshly-submitted project cannot legally reach ``completed`` directly;
    # the tool must raise and leave the status untouched (no corrupted state).
    project = _seed_project(store, status="submitted")
    with pytest.raises(ToolError, match="illegal status transition"):
        await write_report(
            agent_token=_TOKEN,
            project_id=project.id,
            reproduced=[],
            not_reproduced=[],
            summary="too early",
        )
    assert store.projects[project.id].status == "submitted"
    assert store.reports == {}


@pytest.mark.anyio
async def test_write_report_illegal_from_terminal_raises(store: Store) -> None:
    # Once terminal (``completed``), no further transition is legal; the tool
    # must raise rather than attempt an illegal transition out of a terminal.
    project = _seed_project(store, status="completed")
    with pytest.raises(ToolError, match="illegal status transition"):
        await write_report(
            agent_token=_TOKEN,
            project_id=project.id,
            reproduced=[],
            not_reproduced=[],
            summary="already done",
            rejected_for_resources=True,
            rejection_reason="nope",
        )
    assert store.projects[project.id].status == "completed"
    assert store.reports == {}


@pytest.mark.anyio
async def test_write_report_unknown_project_raises(store: Store) -> None:
    with pytest.raises(ToolError, match="Project not found"):
        await write_report(
            agent_token=_TOKEN,
            project_id=uuid4(),
            reproduced=[],
            not_reproduced=[],
            summary="x",
        )
    assert store.reports == {}


# --------------------------------------------------------------------------- #
# set_activity                                                                #
# --------------------------------------------------------------------------- #


@pytest.mark.anyio
async def test_set_activity_updates_the_project(store: Store) -> None:
    project = _seed_project(store, status="running")
    await set_activity(agent_token=_TOKEN, project_id=project.id, activity="running experiment 2")
    assert store.projects[project.id].activity == "running experiment 2"


@pytest.mark.anyio
async def test_set_activity_empty_raises(store: Store) -> None:
    project = _seed_project(store, status="running")
    with pytest.raises(ToolError, match="non-empty"):
        await set_activity(agent_token=_TOKEN, project_id=project.id, activity="   ")
    assert store.projects[project.id].activity is None


@pytest.mark.anyio
async def test_set_activity_wrong_token_raises(store: Store) -> None:
    project = _seed_project(store, status="running")
    with pytest.raises(ToolError, match="Agent token does not match the project"):
        await set_activity(agent_token="wrong", project_id=project.id, activity="x")
    assert store.projects[project.id].activity is None


# --------------------------------------------------------------------------- #
# Mounted MCP app + composed lifespan                                         #
# --------------------------------------------------------------------------- #


@pytest.mark.anyio
async def test_mcp_app_is_mounted_on_the_fastapi_app() -> None:
    # The MCP ASGI sub-app is mounted at /mcp on the real app.
    assert any(getattr(route, "path", None) == "/mcp" for route in app.routes)


@pytest.mark.anyio
async def test_composed_lifespan_starts_seams_and_mcp_session_manager(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The composed lifespan starts our pipeline seams AND the MCP session manager.

    Drives the real app under its composed lifespan: table creation is stubbed so
    no Postgres is opened, the seams are asserted registered (as test_health
    does), and a tool is invoked over the mounted streamable-HTTP transport —
    which only succeeds when FastMCP's session manager started, proving both
    lifespans ran. A Project + minted token is seeded in a shared store so the
    gated tool call authorizes and persists.
    """
    monkeypatch.setenv("DATABASE_URL", "postgresql://user:pass@localhost:5432/db")

    async def _fake_create_tables() -> None:
        return None

    monkeypatch.setattr(main_module, "create_tables", _fake_create_tables)

    store = Store()
    factory = FakeSessionFactory(store)
    monkeypatch.setattr(db, "get_session_factory", lambda: factory)

    async def _override_get_session() -> AsyncGenerator[FakeSession]:
        async with factory() as session:
            yield session

    team = Team(name="t")
    store.teams[team.id] = team
    project = _seed_project(store)

    built = create_app()
    built.dependency_overrides[get_session] = _override_get_session
    try:
        async with lifespan(built):
            # Our pipeline seams are registered for the app's lifetime.
            assert providers.get_experiment_queue() is not None
            assert providers.get_worker_pool() is not None
            assert providers.get_embedding_service() is not None
            assert providers.get_edge_builder() is not None

            # Invoke a tool over the mounted streamable-HTTP transport. A
            # successful tool result proves the MCP session manager started
            # under the composed lifespan (otherwise the transport rejects the
            # session). The streamable-HTTP transport requires the MCP handshake
            # (initialize -> initialized -> tools/call), carrying the issued
            # session id, so drive that exact sequence against the mounted app.
            transport = httpx2.ASGITransport(app=built)
            async with httpx2.AsyncClient(
                transport=transport, base_url="http://testserver"
            ) as client:
                mcp_headers = {
                    "Content-Type": "application/json",
                    "Accept": "application/json, text/event-stream",
                }
                init = await client.post(
                    "/mcp/",
                    headers=mcp_headers,
                    json={
                        "jsonrpc": "2.0",
                        "id": 0,
                        "method": "initialize",
                        "params": {
                            "protocolVersion": "2025-06-18",
                            "capabilities": {},
                            "clientInfo": {"name": "test", "version": "1"},
                        },
                    },
                )
                assert init.status_code == 200
                session_id = init.headers["mcp-session-id"]
                session_headers = {**mcp_headers, "mcp-session-id": session_id}
                notified = await client.post(
                    "/mcp/",
                    headers=session_headers,
                    json={"jsonrpc": "2.0", "method": "notifications/initialized"},
                )
                assert notified.status_code == 202
                response = await client.post(
                    "/mcp/",
                    headers=session_headers,
                    json={
                        "jsonrpc": "2.0",
                        "id": 1,
                        "method": "tools/call",
                        "params": {
                            "name": "declare_experiment",
                            "arguments": {
                                "agent_token": _TOKEN,
                                "project_id": str(project.id),
                                "name": "mounted-table",
                                "number": 7,
                                "hyperparameters": {"lr": 0.1},
                            },
                        },
                    },
                )
    finally:
        built.dependency_overrides.clear()

    assert response.status_code == 200
    payload = _parse_mcp_response(response)
    # The tool persisted an experiment for the project through the transport.
    assert len(store.experiments) == 1
    experiment = next(iter(store.experiments.values()))
    assert experiment.project_id == project.id
    assert experiment.number == 7
    # The structured tool result echoes the new experiment id.
    assert payload["result"]["structuredContent"]["result"] == str(experiment.id)


def _parse_mcp_response(response: httpx2.Response) -> Any:
    """Parse a FastMCP JSON-RPC reply from either JSON or an SSE event body."""
    content_type = response.headers.get("content-type", "")
    if content_type.startswith("text/event-stream"):
        for line in response.text.splitlines():
            if line.startswith("data:"):
                return json.loads(line[len("data:") :].strip())
        raise AssertionError("no SSE data line in MCP response")  # pragma: no cover
    return response.json()
