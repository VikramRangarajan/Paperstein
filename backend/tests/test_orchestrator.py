"""Deterministic tests for the shrunk, agent-driven pipeline orchestrator.

PR C retired the orchestrator's own verify/fix/report machinery: it is now a thin
*launcher*. It resolves the Project, enforces the two credential preconditions,
mints the per-project agent token, records the :class:`~app.models.AgentSession`,
moves the Project ``submitted → running``, invokes the
:class:`~app.pipeline.agent.AgentRunner` seam once under the end-to-end budget,
and then stops. The agent itself drives everything and reports its verdict back
through the in-process MCP tools (``write_report`` et al.), which is what moves
the Project to a terminal state. If the agent returns without having written a
report (the Project is still non-terminal), the launcher defensively fails it.

These tests drive :func:`app.pipeline.orchestrator.run_pipeline` end to end
without Postgres and without real sleeping, reusing the shared in-memory store
and fake session from :mod:`tests.e2e_support` (the same store the MCP tools open
their sessions over, so a fake agent that calls the real MCP tools persists into
the same DB the launcher reads). The fake agents here fake the agent's
*decisions* (what it reports via MCP) while the real MCP tools, status machine,
and report persistence run as the code under test.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from uuid import UUID, uuid4

import pytest

from app import db
from app.mcp_server import write_report
from app.models import Paper, Project, Repository_Reference
from app.pipeline import orchestrator, providers
from app.pipeline.agent import AgentContext, AgentResult, AnalysisResultInput
from app.pipeline.agent_runner import mcp_endpoint
from app.pipeline.orchestrator import DEFAULT_AGENT_PIPELINE_BUDGET_SECONDS, run_pipeline
from app.pipeline.recovery import PIPELINE_STARTED_KEY
from app.pipeline.workspace import workspace_path_for
from tests.e2e_support import FakeSessionFactory, Store
from tests.fakes import HangingAgentRunner


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture(autouse=True)
def _install_session_factory(monkeypatch: pytest.MonkeyPatch) -> Store:
    """Point every DB seam (orchestrator + MCP tools) at one in-memory store."""
    store = Store()
    factory = FakeSessionFactory(store)
    monkeypatch.setattr(db, "get_session_factory", lambda: factory)
    return store


@pytest.fixture
def store(_install_session_factory: Store) -> Store:
    return _install_session_factory


@pytest.fixture(autouse=True)
def _reset_providers():
    yield
    providers.reset_providers()


@pytest.fixture
def _both_credentials(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("KIRO_API_KEY", "kiro-key")
    monkeypatch.setenv("GITHUB_TOKEN", "gh-token")


def _seed_project(store: Store, *, source_ref: str = "arxiv:1234.5678") -> tuple[Project, UUID]:
    """Create a Project + Paper in the store; return the Project and submitter id."""
    paper = Paper(source_ref=source_ref)
    submitter = uuid4()
    project = Project(
        name="demo",
        team_id=uuid4(),
        paper_id=paper.id,
        created_by_user_id=submitter,
        status="submitted",
    )
    store.papers[paper.id] = paper
    store.projects[project.id] = project
    return project, submitter


class _ReportingAgentRunner:
    """A fake agent that drives the real MCP ``write_report`` tool, as the real one would.

    Satisfies the :class:`~app.pipeline.agent.AgentRunner` Protocol structurally.
    Its :meth:`run` reads the per-project agent token the launcher minted (off the
    context), calls the real ``write_report`` MCP tool with the configured verdict
    — exactly the mechanism the real agent uses to reach a terminal state — and
    then returns a minimal valid :class:`AgentResult` sentinel the launcher
    ignores. This fakes the agent's *decision* while exercising the real MCP tool,
    status machine, and report persistence.
    """

    def __init__(
        self,
        *,
        reproduced: list[UUID] | None = None,
        not_reproduced: list[UUID] | None = None,
        rejected_for_resources: bool = False,
        rejection_reason: str | None = None,
    ) -> None:
        self.reproduced = reproduced or []
        self.not_reproduced = not_reproduced or []
        self.rejected_for_resources = rejected_for_resources
        self.rejection_reason = rejection_reason
        self.contexts: list[AgentContext] = []

    async def run(self, ctx: AgentContext) -> AgentResult:
        self.contexts.append(ctx)
        await write_report(
            agent_token=ctx.agent_token,
            project_id=ctx.project_id,
            reproduced=self.reproduced,
            not_reproduced=self.not_reproduced,
            summary="agent verdict",
            rejected_for_resources=self.rejected_for_resources,
            rejection_reason=self.rejection_reason,
        )
        return AgentResult(analysis=AnalysisResultInput(content={}), repo_url="mcp://agent")


class _SilentAgentRunner:
    """A fake agent that returns WITHOUT writing a report (leaves the Project running).

    Satisfies the :class:`~app.pipeline.agent.AgentRunner` Protocol structurally.
    Models a buggy/incomplete agent run that exits without reaching a terminal
    state, so the launcher's defensive terminalization must fail the Project.
    """

    def __init__(self) -> None:
        self.contexts: list[AgentContext] = []

    async def run(self, ctx: AgentContext) -> AgentResult:
        self.contexts.append(ctx)
        return AgentResult(analysis=AnalysisResultInput(content={}), repo_url="mcp://agent")


@pytest.mark.anyio
async def test_unknown_project_id_is_a_noop(store: Store, _both_credentials: None) -> None:
    providers.use_agent_runner(_ReportingAgentRunner())
    # A project id that resolves to no row returns without touching anything.
    await run_pipeline(uuid4(), uuid4())
    assert store.projects == {}
    assert store.agent_sessions == []


@pytest.mark.anyio
async def test_happy_path_launches_and_agent_terminalizes_to_completed(
    store: Store, _both_credentials: None
) -> None:
    project, submitter = _seed_project(store)
    experiment_id = uuid4()
    runner = _ReportingAgentRunner(reproduced=[experiment_id])
    providers.use_agent_runner(runner)

    await run_pipeline(project.id, submitter)

    # The agent's write_report drove the Project to the completed terminal.
    assert store.projects[project.id].status == "completed"

    # The agent was invoked exactly once with the paper source ref, the minted
    # per-project token (where the MCP/internal gate reads it), and a mount path.
    assert len(runner.contexts) == 1
    ctx = runner.contexts[0]
    assert ctx.project_id == project.id
    assert ctx.paper_source_ref == "arxiv:1234.5678"
    assert ctx.repository_url is None
    assert ctx.mount_path
    assert ctx.agent_token
    assert store.projects[project.id].project_metadata["agent_token"] == ctx.agent_token
    # The launch is stamped so startup recovery can tell it from seeded rows.
    assert PIPELINE_STARTED_KEY in store.projects[project.id].project_metadata

    # The AgentSession was recorded, attributed to the submitting User (Req 18.1).
    assert len(store.agent_sessions) == 1
    assert store.agent_sessions[0].started_by_user_id == submitter
    assert store.agent_sessions[0].project_id == project.id
    assert store.agent_sessions[0].team_id == project.team_id

    # The agent's report was persisted with its verdict verbatim.
    assert len(store.reports) == 1
    report = next(iter(store.reports.values()))
    assert report.reproduced == [experiment_id]
    assert report.rejected_for_resources is False


@pytest.mark.anyio
async def test_agent_rejection_terminalizes_to_rejected(
    store: Store, _both_credentials: None
) -> None:
    project, submitter = _seed_project(store)
    reason = "Experiments require a GPU; too heavy for the demo."
    providers.use_agent_runner(
        _ReportingAgentRunner(rejected_for_resources=True, rejection_reason=reason)
    )

    await run_pipeline(project.id, submitter)

    # The agent judged the paper too heavy and reported a resource rejection.
    assert store.projects[project.id].status == "rejected"
    assert store.projects[project.id].rejection_reason == reason
    report = next(iter(store.reports.values()))
    assert report.rejected_for_resources is True
    assert report.rejection_reason == reason


@pytest.mark.anyio
async def test_missing_kiro_api_key_fails_before_agent_invoked(
    store: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("KIRO_API_KEY", raising=False)
    monkeypatch.setenv("GITHUB_TOKEN", "gh-token")
    project, submitter = _seed_project(store)
    runner = _ReportingAgentRunner()
    providers.use_agent_runner(runner)

    await run_pipeline(project.id, submitter)

    # Failed before the agent ran: no token minted, no AgentSession, no agent call.
    assert store.projects[project.id].status == "failed"
    assert "KIRO_API_KEY" in (store.projects[project.id].error_message or "")
    assert "agent_token" not in store.projects[project.id].project_metadata
    assert store.agent_sessions == []
    assert runner.contexts == []


@pytest.mark.anyio
async def test_empty_kiro_api_key_is_treated_as_absent(
    store: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("KIRO_API_KEY", "")
    monkeypatch.setenv("GITHUB_TOKEN", "gh-token")
    project, submitter = _seed_project(store)
    providers.use_agent_runner(_ReportingAgentRunner())

    await run_pipeline(project.id, submitter)

    assert store.projects[project.id].status == "failed"
    assert "KIRO_API_KEY" in (store.projects[project.id].error_message or "")


@pytest.mark.anyio
async def test_missing_github_token_fails_before_agent_invoked(
    store: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("KIRO_API_KEY", "kiro-key")
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    project, submitter = _seed_project(store)
    runner = _ReportingAgentRunner()
    providers.use_agent_runner(runner)

    await run_pipeline(project.id, submitter)

    assert store.projects[project.id].status == "failed"
    assert "GITHUB_TOKEN" in (store.projects[project.id].error_message or "")
    # Failed at the precondition before the agent ran: no token, no session.
    assert "agent_token" not in store.projects[project.id].project_metadata
    assert store.agent_sessions == []
    assert runner.contexts == []


@pytest.mark.anyio
async def test_empty_github_token_is_treated_as_absent(
    store: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("KIRO_API_KEY", "kiro-key")
    monkeypatch.setenv("GITHUB_TOKEN", "")
    project, submitter = _seed_project(store)
    providers.use_agent_runner(_ReportingAgentRunner())

    await run_pipeline(project.id, submitter)

    assert store.projects[project.id].status == "failed"
    assert "GITHUB_TOKEN" in (store.projects[project.id].error_message or "")


@pytest.mark.anyio
async def test_agent_pipeline_budget_timeout_fails_and_cancels_agent(
    store: Store, _both_credentials: None
) -> None:
    project, submitter = _seed_project(store)
    runner = HangingAgentRunner()
    providers.use_agent_runner(runner)

    # A tiny budget trips the end-to-end wall-clock timeout deterministically.
    await run_pipeline(project.id, submitter, agent_budget_seconds=0.01)

    # The Project failed with a timeout message and the agent was cancelled.
    assert store.projects[project.id].status == "failed"
    assert "wall-clock budget" in (store.projects[project.id].error_message or "")
    assert runner.cancelled is True
    # The agent was launched (running state was reached, token minted, session
    # recorded) before the timeout.
    assert len(runner.contexts) == 1
    assert store.projects[project.id].project_metadata["agent_token"]
    assert len(store.agent_sessions) == 1


@pytest.mark.anyio
async def test_agent_returns_without_terminalizing_is_defensively_failed(
    store: Store, _both_credentials: None
) -> None:
    project, submitter = _seed_project(store)
    runner = _SilentAgentRunner()
    providers.use_agent_runner(runner)

    await run_pipeline(project.id, submitter)

    # The agent returned without writing a report, leaving the Project in
    # ``running``; the launcher defensively fails it so it is never stuck.
    assert len(runner.contexts) == 1
    assert store.projects[project.id].status == "failed"
    assert "without writing a report" in (store.projects[project.id].error_message or "")
    # No report was written (the agent never reported one; the launcher writes none).
    assert store.reports == {}


class _CrashingAgentRunner:
    """A fake agent whose run raises ``exc`` (optionally after reporting a verdict)."""

    def __init__(self, exc: BaseException, *, report_first: bool = False) -> None:
        self.exc = exc
        self.report_first = report_first
        self.contexts: list[AgentContext] = []

    async def run(self, ctx: AgentContext) -> AgentResult:
        self.contexts.append(ctx)
        if self.report_first:
            await write_report(
                agent_token=ctx.agent_token,
                project_id=ctx.project_id,
                reproduced=[],
                not_reproduced=[],
                summary="verdict",
            )
        raise self.exc


@pytest.mark.anyio
async def test_workspace_is_created_provisioned_and_handed_to_the_agent(
    store: Store, _both_credentials: None, tmp_path: Path
) -> None:
    project, submitter = _seed_project(store)
    runner = _SilentAgentRunner()
    providers.use_agent_runner(runner)

    await run_pipeline(project.id, submitter)

    workspace = workspace_path_for(project.id)
    assert workspace == tmp_path.resolve() / str(project.id)
    assert runner.contexts[0].mount_path == str(workspace)
    assert workspace.is_dir()
    provisioned = workspace / ".kiro" / "agents" / "paperstein.json"
    source = json.loads(
        (Path(__file__).resolve().parents[2] / ".kiro" / "agents" / "paperstein.json").read_text(
            encoding="utf-8"
        )
    )
    source["mcpServers"]["paperstein"]["url"] = mcp_endpoint()
    assert json.loads(provisioned.read_text(encoding="utf-8")) == source
    (agent_session,) = store.agent_sessions
    assert agent_session.agent_metadata == {"mount_path": str(workspace)}


@pytest.mark.anyio
async def test_missing_agent_definition_fails_the_project_cleanly(
    store: Store, _both_credentials: None, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("PAPERSTEIN_AGENT_DEF", str(tmp_path / "nope.json"))
    project, submitter = _seed_project(store)
    runner = _SilentAgentRunner()
    providers.use_agent_runner(runner)

    await run_pipeline(project.id, submitter)

    assert runner.contexts == []
    assert store.projects[project.id].status == "failed"
    message = store.projects[project.id].error_message or ""
    assert "agent definition was not found" in message
    assert "PAPERSTEIN_AGENT_DEF" in message
    assert "agent_token" not in store.projects[project.id].project_metadata


@pytest.mark.anyio
async def test_runner_crash_fails_the_project_and_redacts_secrets(
    store: Store, _both_credentials: None
) -> None:
    project, submitter = _seed_project(store)
    providers.use_agent_runner(
        _CrashingAgentRunner(FileNotFoundError("no kiro-cli; key=kiro-key tok=gh-token"))
    )

    await run_pipeline(project.id, submitter)

    assert store.projects[project.id].status == "failed"
    message = store.projects[project.id].error_message or ""
    assert message.startswith("The agent run crashed: FileNotFoundError: no kiro-cli")
    assert "kiro-key" not in message
    assert "gh-token" not in message
    assert message.count("[redacted]") == 2


@pytest.mark.anyio
async def test_runner_crash_after_a_verdict_keeps_the_terminal_status(
    store: Store, _both_credentials: None
) -> None:
    project, submitter = _seed_project(store)
    providers.use_agent_runner(_CrashingAgentRunner(RuntimeError("boom"), report_first=True))

    await run_pipeline(project.id, submitter)

    assert store.projects[project.id].status == "completed"
    assert store.projects[project.id].error_message is None


@pytest.mark.anyio
async def test_runner_cancellation_still_propagates(store: Store, _both_credentials: None) -> None:
    project, submitter = _seed_project(store)
    providers.use_agent_runner(_CrashingAgentRunner(asyncio.CancelledError()))

    with pytest.raises(asyncio.CancelledError):
        await run_pipeline(project.id, submitter)


def test_mint_agent_token_is_unguessable_and_unique() -> None:
    tokens = {orchestrator._mint_agent_token() for _ in range(100)}
    # All distinct and non-trivially long (token_urlsafe(32)).
    assert len(tokens) == 100
    assert all(len(token) >= 32 for token in tokens)


def test_agent_pipeline_budget_is_distinct_from_per_experiment_cap() -> None:
    from app.pipeline import queue as queue_module

    # The two budgets are separate, separately-configurable concepts and must
    # not share a constant, even though they happen to share the 1-hour default.
    assert (
        orchestrator.DEFAULT_AGENT_PIPELINE_BUDGET_SECONDS
        is not queue_module.DEFAULT_EXPERIMENT_WALLCLOCK_SECONDS
    )
    assert DEFAULT_AGENT_PIPELINE_BUDGET_SECONDS == 3600.0


@pytest.mark.anyio
async def test_agent_budget_env_override_trips_timeout(
    store: Store, _both_credentials: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    # With no explicit budget, PAPERSTEIN_AGENT_BUDGET_SECONDS bounds the agent.
    monkeypatch.setenv(orchestrator.AGENT_BUDGET_ENV, "0.01")
    project, submitter = _seed_project(store)
    providers.use_agent_runner(HangingAgentRunner())

    await run_pipeline(project.id, submitter)

    assert "wall-clock budget of 0.01s" in (store.projects[project.id].error_message or "")


@pytest.mark.parametrize(
    ("raw", "expected"), [("", 3600.0), ("abc", 3600.0), ("-5", 3600.0), ("7200", 7200.0)]
)
def test_agent_budget_from_env(monkeypatch: pytest.MonkeyPatch, raw: str, expected: float) -> None:
    monkeypatch.setenv(orchestrator.AGENT_BUDGET_ENV, raw)
    assert orchestrator.agent_budget_from_env() == expected


@pytest.mark.anyio
async def test_linked_repository_is_passed_to_the_agent(
    store: Store, _both_credentials: None
) -> None:
    # The repository the submitter linked reaches the agent's context.
    project, submitter = _seed_project(store)
    repo = Repository_Reference(
        host_url="https://github.com/tkipf/pygcn", owner="tkipf", name="pygcn"
    )
    store.repositories[repo.id] = repo
    store.papers[project.paper_id].repository_reference_id = repo.id
    runner = _ReportingAgentRunner(reproduced=[])
    providers.use_agent_runner(runner)

    await run_pipeline(project.id, submitter)

    assert runner.contexts[0].repository_url == "https://github.com/tkipf/pygcn"
