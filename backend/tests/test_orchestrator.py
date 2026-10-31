"""Deterministic tests for the pipeline orchestrator (Tasks 15.1 and 15.2).

These drive :func:`app.pipeline.orchestrator.run_pipeline` end to end without
Postgres and without real sleeping. A small in-memory fake session (an
entity-keyed store, like ``test_queue.py``'s ``_Store``/``_FakeSession``) stands
in for the async session the orchestrator opens per run (substituted through the
:func:`app.db.get_session_factory` seam), the Task 13 :class:`FakeAgentRunner`
supplies a canned SUCCESS result (or a configurable ``rejection_reason`` /
``error``), and a fake :class:`ExperimentQueue` records the baseline run ids
enqueued for ``config_found`` experiments. The happy path asserts the status
progression ``submitted → analyzing → forking → fixing`` plus every persisted
record; the two precondition failures (missing ``KIRO_API_KEY`` before the agent
runs, missing ``GITHUB_TOKEN`` at acquisition) assert the Project moves to
``failed`` with a descriptive ``error_message``.

The Task 15.2 tests cover the budget/timeout and outcome-branching paths: a
:class:`HangingAgentRunner` paired with a tiny budget trips the end-to-end
agent-pipeline wall-clock timeout (→ ``failed``, agent cancelled, no analysis
persisted); a rejection result reaches the distinct ``rejected`` terminal with a
``rejection_reason`` and no partial data; an error result reaches ``failed``
persisting no ``Analysis_Result``; a fix-operation error retains Fix_Records
already persisted for the Project; and the agent-pipeline budget constant is
asserted distinct from the per-experiment cap in :mod:`app.pipeline.queue`.
"""

from __future__ import annotations

from types import TracebackType
from uuid import UUID, uuid4

import pytest

from app import db
from app.models import (
    AgentSession,
    Analysis_Result,
    Experiment,
    ExperimentRun,
    Fix_Record,
    Paper,
    Project,
    Repository_Reference,
)
from app.pipeline import orchestrator, providers
from app.pipeline import queue as queue_module
from app.pipeline.orchestrator import run_pipeline
from tests.fakes import FakeAgentRunner, HangingAgentRunner


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


class _Store:
    """An in-memory stand-in for the database, keyed by model type then id."""

    def __init__(self) -> None:
        self.projects: dict[UUID, Project] = {}
        self.papers: dict[UUID, Paper] = {}
        self.analyses: list[Analysis_Result] = []
        self.experiments: dict[UUID, Experiment] = {}
        self.repositories: dict[UUID, Repository_Reference] = {}
        self.fix_records: list[Fix_Record] = []
        self.agent_sessions: list[AgentSession] = []
        self.runs: dict[UUID, ExperimentRun] = {}

    def _by_type(self, model: type) -> dict[UUID, object]:
        if model is Project:
            return self.projects  # type: ignore[return-value]
        if model is Paper:
            return self.papers  # type: ignore[return-value]
        if model is Experiment:
            return self.experiments  # type: ignore[return-value]
        if model is Repository_Reference:
            return self.repositories  # type: ignore[return-value]
        return self.runs  # type: ignore[return-value]


class _FakeSession:
    """A fake async session backed by a shared :class:`_Store`.

    ``add`` stores keyed rows (so ``get``/``execute`` resolve them) and appends
    list-only rows (Analysis_Result/Fix_Record/AgentSession) to their stores so
    the test can assert what was persisted.
    """

    def __init__(self, store: _Store) -> None:
        self._store = store
        self.commits = 0

    async def __aenter__(self) -> _FakeSession:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        return None

    async def get(self, model: type, ident: UUID) -> object | None:
        return self._store._by_type(model).get(ident)

    def add(self, obj: object) -> None:
        if isinstance(obj, Analysis_Result):
            if obj not in self._store.analyses:
                self._store.analyses.append(obj)
        elif isinstance(obj, Fix_Record):
            if obj not in self._store.fix_records:
                self._store.fix_records.append(obj)
        elif isinstance(obj, AgentSession):
            if obj not in self._store.agent_sessions:
                self._store.agent_sessions.append(obj)
        elif isinstance(obj, Project | Paper | Experiment | Repository_Reference | ExperimentRun):
            self._store._by_type(type(obj))[obj.id] = obj

    async def commit(self) -> None:
        self.commits += 1

    async def refresh(self, obj: object) -> None:
        return None

    async def execute(self, statement: object) -> _FakeResult:
        # The only ORM query the orchestrator issues selects the Project's
        # Experiments for the baseline fan-out.
        return _FakeResult(list(self._store.experiments.values()))


class _FakeResult:
    """A minimal stand-in for an async ``Result`` yielding scalar rows."""

    def __init__(self, rows: list[object]) -> None:
        self._rows = rows

    def scalars(self) -> _FakeScalars:
        return _FakeScalars(self._rows)


class _FakeScalars:
    def __init__(self, rows: list[object]) -> None:
        self._rows = rows

    def all(self) -> list[object]:
        return self._rows


class _FakeSessionFactory:
    """Callable standing in for :func:`app.db.get_session_factory`'s factory."""

    def __init__(self, store: _Store) -> None:
        self._store = store
        self.sessions: list[_FakeSession] = []

    def __call__(self) -> _FakeSession:
        session = _FakeSession(self._store)
        self.sessions.append(session)
        return session


class _FakeQueue:
    """Records the run ids enqueued, standing in for the ExperimentQueue."""

    def __init__(self) -> None:
        self.enqueued: list[UUID] = []

    async def enqueue(self, run_id: UUID) -> None:
        self.enqueued.append(run_id)


def _seed_project(store: _Store, *, source_ref: str = "arxiv:1234.5678") -> tuple[Project, UUID]:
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


@pytest.fixture(autouse=True)
def _install_session_factory(monkeypatch: pytest.MonkeyPatch) -> _Store:
    """Point the orchestrator's session factory at a fresh in-memory store."""
    store = _Store()
    factory = _FakeSessionFactory(store)
    monkeypatch.setattr(db, "get_session_factory", lambda: factory)
    return store


@pytest.fixture
def store(_install_session_factory: _Store) -> _Store:
    return _install_session_factory


@pytest.fixture(autouse=True)
def _reset_providers():
    yield
    providers.reset_providers()


@pytest.fixture
def _both_credentials(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("KIRO_API_KEY", "kiro-key")
    monkeypatch.setenv("GITHUB_TOKEN", "gh-token")


@pytest.mark.anyio
async def test_happy_path_drives_submitted_to_fixing_and_persists(
    store: _Store, _both_credentials: None
) -> None:
    project, submitter = _seed_project(store)
    runner = FakeAgentRunner()
    providers.use_agent_runner(runner)
    queue = _FakeQueue()
    providers.use_experiment_queue(queue)  # type: ignore[arg-type]

    await run_pipeline(project.id, submitter)

    # Status advanced all the way to fixing through the legal transitions.
    assert project.status == "fixing"

    # The agent was invoked exactly once with the paper source ref, the minted
    # per-project token, and the mount path.
    assert len(runner.contexts) == 1
    ctx = runner.contexts[0]
    assert ctx.project_id == project.id
    assert ctx.paper_source_ref == "arxiv:1234.5678"
    assert ctx.mount_path
    # The minted token is where the internal gate reads it.
    assert project.project_metadata["agent_token"] == ctx.agent_token
    assert ctx.agent_token

    # The AgentSession is recorded, attributed to the submitting User (Req 18.1).
    assert len(store.agent_sessions) == 1
    assert store.agent_sessions[0].started_by_user_id == submitter
    assert store.agent_sessions[0].project_id == project.id
    assert store.agent_sessions[0].team_id == project.team_id

    # Exactly one Analysis_Result from the agent's analysis (Req 2.3).
    assert len(store.analyses) == 1
    assert store.analyses[0].content == {"title": "Demo paper", "experiments": 1}

    # One Experiment per declared experiment, carrying config_found (Req 12.1/12.2).
    experiments = list(store.experiments.values())
    assert len(experiments) == 1
    assert experiments[0].name == "baseline-accuracy"
    assert experiments[0].number == 1
    assert experiments[0].hyperparameters == {"lr": 0.01}
    assert experiments[0].config_found is True

    # The acquired repo URL + Repository_Reference persisted (Req 3.2/3.3).
    assert project.repo_url == "https://github.com/acme/demo"
    repos = list(store.repositories.values())
    assert len(repos) == 1
    assert (repos[0].owner, repos[0].name) == ("acme", "demo")
    assert store.papers[project.paper_id].repository_reference_id == repos[0].id

    # Track A: one baseline run enqueued for the config_found experiment (Req 13.1).
    assert len(queue.enqueued) == 1
    enqueued_run = store.runs[queue.enqueued[0]]
    assert enqueued_run.experiment_id == experiments[0].id
    assert enqueued_run.variant == "baseline"
    assert enqueued_run.status == "queued"

    # Track B: the reported Fix_Record persisted (Req 4.3).
    assert len(store.fix_records) == 1
    assert store.fix_records[0].category == "dependencies"
    assert store.fix_records[0].project_id == project.id


@pytest.mark.anyio
async def test_experiment_without_config_found_enqueues_no_baseline(
    store: _Store, _both_credentials: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    project, submitter = _seed_project(store)

    # An agent result whose single experiment has no located config and no fixes
    # (Req 4.5: zero fixes persists zero Fix_Records and the DAG continues).
    from app.pipeline.agent import (
        AgentResult,
        AnalysisResultInput,
        ExperimentSpec,
    )

    async def _run(ctx: object) -> AgentResult:
        return AgentResult(
            analysis=AnalysisResultInput(content={"x": 1}),
            repo_url="https://github.com/acme/demo",
            repository_reference=None,
            experiments=[ExperimentSpec(name="no-config", number=1, config_found=False)],
            fix_records=[],
        )

    class _Runner:
        run = staticmethod(_run)

    providers.use_agent_runner(_Runner())  # type: ignore[arg-type]
    queue = _FakeQueue()
    providers.use_experiment_queue(queue)  # type: ignore[arg-type]

    await run_pipeline(project.id, submitter)

    assert project.status == "fixing"
    # No config_found experiment → no baseline run enqueued (Track A no-op).
    assert queue.enqueued == []
    # No repository_reference reported → the Paper's reference stays unset.
    assert store.papers[project.paper_id].repository_reference_id is None
    assert store.repositories == {}
    # Zero reported fixes persists zero Fix_Records (Req 4.5).
    assert store.fix_records == []


@pytest.mark.anyio
async def test_missing_kiro_api_key_fails_before_agent_invoked(
    store: _Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("KIRO_API_KEY", raising=False)
    monkeypatch.setenv("GITHUB_TOKEN", "gh-token")
    project, submitter = _seed_project(store)
    runner = FakeAgentRunner()
    providers.use_agent_runner(runner)

    await run_pipeline(project.id, submitter)

    # Failed before the agent ran, with a descriptive error_message (Req 2.6).
    assert project.status == "failed"
    assert project.error_message is not None
    assert "KIRO_API_KEY" in project.error_message
    assert runner.contexts == []
    # Nothing downstream was persisted.
    assert store.analyses == []
    assert store.agent_sessions == []
    assert store.experiments == {}


@pytest.mark.anyio
async def test_empty_kiro_api_key_is_treated_as_absent(
    store: _Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("KIRO_API_KEY", "")
    monkeypatch.setenv("GITHUB_TOKEN", "gh-token")
    project, submitter = _seed_project(store)
    runner = FakeAgentRunner()
    providers.use_agent_runner(runner)

    await run_pipeline(project.id, submitter)

    assert project.status == "failed"
    assert runner.contexts == []


@pytest.mark.anyio
async def test_missing_github_token_fails_at_acquisition(
    store: _Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("KIRO_API_KEY", "kiro-key")
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    project, submitter = _seed_project(store)
    runner = FakeAgentRunner()
    providers.use_agent_runner(runner)
    queue = _FakeQueue()
    providers.use_experiment_queue(queue)  # type: ignore[arg-type]

    await run_pipeline(project.id, submitter)

    # The agent still ran (analysis happened), but acquisition failed (Req 3.5).
    assert len(runner.contexts) == 1
    assert project.status == "failed"
    assert project.error_message is not None
    assert "GITHUB_TOKEN" in project.error_message
    # The analysis/experiments from the completed analyze step are persisted, but
    # the repo was never acquired and no baseline runs were enqueued.
    assert len(store.analyses) == 1
    assert project.repo_url is None
    assert store.repositories == {}
    assert queue.enqueued == []


@pytest.mark.anyio
async def test_unknown_project_id_is_a_noop(store: _Store, _both_credentials: None) -> None:
    runner = FakeAgentRunner()
    providers.use_agent_runner(runner)

    # No such Project row: the orchestrator returns without invoking the agent.
    await run_pipeline(uuid4(), uuid4())

    assert runner.contexts == []
    assert store.agent_sessions == []


@pytest.mark.anyio
async def test_agent_pipeline_budget_timeout_fails_and_cancels_agent(
    store: _Store, _both_credentials: None
) -> None:
    project, submitter = _seed_project(store)
    runner = HangingAgentRunner()
    providers.use_agent_runner(runner)  # type: ignore[arg-type]
    queue = _FakeQueue()
    providers.use_experiment_queue(queue)  # type: ignore[arg-type]

    # A tiny budget trips the end-to-end wall-clock timeout; the agent awaits an
    # Event that is never set, so no real sleeping occurs (Req 2.4).
    await run_pipeline(project.id, submitter, agent_budget_seconds=0.01)

    # Timed out into ``failed`` with a descriptive timeout error_message.
    assert project.status == "failed"
    assert project.error_message is not None
    assert "budget" in project.error_message
    # The agent was invoked once and then cancelled by the timeout.
    assert len(runner.contexts) == 1
    assert runner.cancelled is True
    # The result never arrived, so nothing downstream was persisted.
    assert store.analyses == []
    assert store.experiments == {}
    assert store.repositories == {}
    assert store.fix_records == []
    assert queue.enqueued == []
    assert project.repo_url is None


@pytest.mark.anyio
async def test_agent_rejection_reaches_rejected_with_reason_and_no_partial_data(
    store: _Store, _both_credentials: None
) -> None:
    project, submitter = _seed_project(store)
    runner = FakeAgentRunner(rejection_reason="Experiments require a GPU; too heavy for the demo.")
    providers.use_agent_runner(runner)
    queue = _FakeQueue()
    providers.use_experiment_queue(queue)  # type: ignore[arg-type]

    await run_pipeline(project.id, submitter)

    # The agent judged the paper too heavy: ``rejected`` (distinct from failed)
    # via the legal analyzing→rejected edge, with the reason persisted (Req 15.1).
    assert project.status == "rejected"
    assert project.rejection_reason == "Experiments require a GPU; too heavy for the demo."
    assert project.error_message is None
    # The agent ran once; a rejection carries no partial success data (Req 15.3).
    assert len(runner.contexts) == 1
    assert store.analyses == []
    assert store.experiments == {}
    assert store.repositories == {}
    assert store.fix_records == []
    assert queue.enqueued == []
    assert project.repo_url is None


@pytest.mark.anyio
async def test_agent_error_reaches_failed_and_persists_no_analysis(
    store: _Store, _both_credentials: None
) -> None:
    project, submitter = _seed_project(store)
    runner = FakeAgentRunner(error="The analysis was malformed and could not be parsed.")
    providers.use_agent_runner(runner)
    queue = _FakeQueue()
    providers.use_experiment_queue(queue)  # type: ignore[arg-type]

    await run_pipeline(project.id, submitter)

    # A malformed/incomplete analysis fails the Project and persists no
    # Analysis_Result (Req 2.5); the reported cause is in the error_message.
    assert project.status == "failed"
    assert project.error_message is not None
    assert "malformed" in project.error_message
    assert project.rejection_reason is None
    assert len(runner.contexts) == 1
    assert store.analyses == []
    assert store.experiments == {}
    assert store.repositories == {}
    assert queue.enqueued == []
    assert project.repo_url is None


@pytest.mark.anyio
async def test_fix_operation_failure_fails_and_retains_persisted_fix_records(
    store: _Store, _both_credentials: None
) -> None:
    project, submitter = _seed_project(store)

    # Model a fix-operation failure reported through the agent error channel:
    # a Fix_Record was already persisted for the Project (an earlier applied fix)
    # when the run fails. The error branch must set ``failed`` with a message
    # indicating which fix operation failed and retain the record (Req 4.6).
    existing = Fix_Record(
        project_id=project.id,
        category="dependencies",
        summary="Pinned numpy before the failing entry-point fix.",
    )
    store.fix_records.append(existing)

    runner = FakeAgentRunner(
        error="fix operation 'entry_point' failed: could not patch the entry point."
    )
    providers.use_agent_runner(runner)
    queue = _FakeQueue()
    providers.use_experiment_queue(queue)  # type: ignore[arg-type]

    await run_pipeline(project.id, submitter)

    # Failed with a message naming the fix operation that failed (Req 4.6).
    assert project.status == "failed"
    assert project.error_message is not None
    assert "entry_point" in project.error_message
    # The already-persisted Fix_Record is retained, never rolled back (Req 4.6).
    assert store.fix_records == [existing]
    # No partial Analysis_Result is persisted on the error path.
    assert store.analyses == []


def test_agent_pipeline_budget_is_distinct_from_per_experiment_cap() -> None:
    # The two wall-clock caps are separate, separately configurable constants:
    # the agent-pipeline budget lives on the orchestrator and the per-experiment
    # cap on the queue, so they do not reuse the same constant even though they
    # share the 1-hour default (Req 13.4, 15.4).
    assert (
        orchestrator.DEFAULT_AGENT_PIPELINE_BUDGET_SECONDS
        is not queue_module.DEFAULT_EXPERIMENT_WALLCLOCK_SECONDS
    )
    assert orchestrator.DEFAULT_AGENT_PIPELINE_BUDGET_SECONDS == 3600.0
    # They are distinct module-level names, not a shared alias.
    assert "DEFAULT_AGENT_PIPELINE_BUDGET_SECONDS" not in vars(queue_module)
    assert "DEFAULT_EXPERIMENT_WALLCLOCK_SECONDS" not in vars(orchestrator)


def test_mint_agent_token_is_unguessable_and_unique() -> None:
    first = orchestrator._mint_agent_token()
    second = orchestrator._mint_agent_token()
    assert first != second
    assert len(first) >= 32
