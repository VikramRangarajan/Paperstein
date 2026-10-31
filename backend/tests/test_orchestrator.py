"""Deterministic tests for the pipeline orchestrator (Tasks 15.1, 15.2, 15.3).

These drive :func:`app.pipeline.orchestrator.run_pipeline` end to end without
Postgres and without real sleeping. A small in-memory fake session stands in for
the async session the orchestrator opens per run (substituted through the
:func:`app.db.get_session_factory` seam), the Task 13 :class:`FakeAgentRunner`
supplies a canned SUCCESS result (or a configurable ``rejection_reason`` /
``error``), and the baseline/verify fan-out runs through the **real**
:class:`~app.pipeline.queue.ExperimentQueue` wired to the same shared store and
driven by a configurable fake worker pool, so completion is awaited through the
queue's :meth:`~app.pipeline.queue.ExperimentQueue.join` (no sleeping).

Cross-session identity maps (so the stale-read bug is testable)
---------------------------------------------------------------
Production topology: the orchestrator creates the ExperimentRun rows on its own
long-lived session (so they live in *that* session's SQLAlchemy identity map)
while the queue consumer writes the worker's real metrics/status from a
**separate** per-run session, and the shared factory uses
``expire_on_commit=False``. To make that topology visible, :class:`_FakeSession`
models a per-session **identity map** over a shared backing :class:`_Store` (the
"DB"): ``add``/``get`` cache a session-local instance keyed by ``(type, id)``,
``commit`` flushes each cached instance's state onto a *distinct* backing row,
and a session that already cached a row keeps returning its stale instance until
:meth:`_FakeSession.refresh` reloads it from the backing store. So the
orchestrator session (which cached each run at enqueue time) would, without
``refresh``, read the stale ``queued``/empty instance rather than the consumer's
persisted metrics — exactly the blocking bug — so
:func:`test_all_reproduce_reads_the_workers_final_metrics` fails against the
pre-refresh code and passes once the orchestrator refreshes.

The two precondition failures (missing ``KIRO_API_KEY`` before the agent runs, missing
``GITHUB_TOKEN`` at acquisition) assert the Project moves to ``failed`` with a
descriptive ``error_message``.

The Task 15.2 tests cover the budget/timeout and outcome-branching paths: a
:class:`HangingAgentRunner` paired with a tiny budget trips the end-to-end
agent-pipeline wall-clock timeout (→ ``failed``, agent cancelled, no analysis
persisted); a rejection result reaches the distinct ``rejected`` terminal with a
``rejection_reason`` and no partial data; an error result reaches ``failed``
persisting no ``Analysis_Result``; a fix-operation error retains Fix_Records
already persisted for the Project; and the agent-pipeline budget constant is
asserted distinct from the per-experiment cap in :mod:`app.pipeline.queue`.

The Task 15.3 tests cover the verification loop: a success run reaches
``completed`` producing ``fixed``-variant runs; an all-reproduce-first-try run
completes without a re-fix retry; a mismatch-then-reproduce run retries the
agent's re-fix and then completes; a retries-exhausted run still completes (per
Req 14.4) with the non-reproduction recorded on the fixed runs; and an
unrecoverable agent error during the re-fix moves the Project to ``failed``.
"""

from __future__ import annotations

import copy
from datetime import UTC, datetime
from pathlib import Path
from types import TracebackType
from uuid import UUID, uuid4

import pytest
from sqlmodel import select

from app import db
from app.models import (
    AgentSession,
    Analysis_Result,
    Experiment,
    ExperimentRun,
    Fix_Record,
    Paper,
    Project,
    Report,
    Repository_Reference,
)
from app.pipeline import orchestrator, providers
from app.pipeline import queue as queue_module
from app.pipeline.agent import (
    AgentContext,
    AgentResult,
    AnalysisResultInput,
    ExperimentSpec,
    FixRecordInput,
    RepositoryReferenceInput,
)
from app.pipeline.containers import ExperimentOutcome
from app.pipeline.orchestrator import DEFAULT_MAX_VERIFY_RETRIES, run_pipeline
from app.pipeline.queue import ExperimentQueue
from app.pipeline.report import persist_report
from tests.fake_session import FakeResult, filter_rows
from tests.fakes import FakeAgentRunner, FakeWorkerPool, HangingAgentRunner


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


# Keyed entity types participate in the identity-map/backing-store model; the
# remaining types (Analysis_Result/Fix_Record/AgentSession) are append-only
# "persisted" lists the tests assert against directly.
_KEYED = (Project, Paper, Experiment, Repository_Reference, ExperimentRun, Report)


class _Store:
    """The shared backing store (the "DB") for the fake sessions.

    Keyed rows (:data:`_KEYED`) are the *persisted* canonical instances that
    sessions flush their own copies onto and reload from; each is a distinct
    object from any session's identity-mapped instance, so one session's commit
    is invisible to another session until it :meth:`_FakeSession.refresh`\\ es.
    List-only rows are appended as-is so a test can assert what was persisted.
    """

    def __init__(self) -> None:
        self.projects: dict[UUID, Project] = {}
        self.papers: dict[UUID, Paper] = {}
        self.analyses: list[Analysis_Result] = []
        self.experiments: dict[UUID, Experiment] = {}
        self.repositories: dict[UUID, Repository_Reference] = {}
        self.fix_records: list[Fix_Record] = []
        self.agent_sessions: list[AgentSession] = []
        self.runs: dict[UUID, ExperimentRun] = {}
        self.reports: dict[UUID, Report] = {}

    def _by_type(self, model: type) -> dict[UUID, object]:
        if model is Project:
            return self.projects  # type: ignore[return-value]
        if model is Paper:
            return self.papers  # type: ignore[return-value]
        if model is Experiment:
            return self.experiments  # type: ignore[return-value]
        if model is Repository_Reference:
            return self.repositories  # type: ignore[return-value]
        if model is Report:
            return self.reports  # type: ignore[return-value]
        return self.runs  # type: ignore[return-value]

    def _backing_for(self, obj: object) -> object:
        return self._by_type(type(obj))[obj.id]  # type: ignore[attr-defined]


def _sync_state(dst: object, src: object) -> None:
    """Copy ``src``'s field state onto ``dst`` in place (a flush / reload step).

    Mirrors how a flush writes a session instance's attributes to the row and
    how ``refresh`` reloads a row's attributes onto an instance: it overwrites
    the target's ``__dict__`` with a deep copy of the source's, so mutable
    members (``metrics``/``project_metadata``) are not aliased between the two
    distinct objects and a later mutation on one side cannot leak to the other.
    """
    dst.__dict__.clear()
    dst.__dict__.update(copy.deepcopy(src.__dict__))


class _FakeSession:
    """A fake async session with its own identity map over a shared :class:`_Store`.

    Models SQLAlchemy's per-session identity map plus ``expire_on_commit=False``:
    ``add``/``get`` cache a session-local instance keyed by ``(type, id)``,
    ``commit`` flushes each cached keyed instance onto a *distinct* backing row
    in the store, and ``get`` returns the cached instance on a repeat lookup
    (never silently picking up another session's committed changes). Only
    :meth:`refresh` reloads a cached instance from the backing store, so the
    orchestrator's stale post-enqueue instance is corrected only when the code
    explicitly refreshes it. List-only rows are appended to the store on ``add``.
    """

    def __init__(self, store: _Store) -> None:
        self._store = store
        self._identity: dict[tuple[type, UUID], object] = {}
        self._pending: set[tuple[type, UUID]] = set()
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
        key = (model, ident)
        cached = self._identity.get(key)
        if cached is not None:
            # Return this session's own instance; do NOT pick up other sessions'
            # committed state without an explicit refresh (expire_on_commit=False).
            return cached
        backing = self._store._by_type(model).get(ident)
        if backing is None:
            return None
        # Load a distinct session-local copy into this session's identity map.
        local = copy.deepcopy(backing)
        self._identity[key] = local
        return local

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
        elif isinstance(obj, _KEYED):
            key = (type(obj), obj.id)
            self._identity[key] = obj
            # Mark dirty so commit flushes it. Like SQLAlchemy, a session only
            # writes the rows it is tracking; crucially it never re-flushes
            # another session's row it merely read, so one session cannot clobber
            # another's committed state with a stale instance.
            self._pending.add(key)

    async def commit(self) -> None:
        # Flush only the instances added/modified since the last commit onto
        # their distinct backing rows, then clear the dirty set.
        self.commits += 1
        for key in self._pending:
            model, ident = key
            obj = self._identity[key]
            backing = self._store._by_type(model)
            existing = backing.get(ident)
            if existing is None:
                backing[ident] = copy.deepcopy(obj)
            elif existing is not obj:
                _sync_state(existing, obj)
        self._pending.clear()

    async def refresh(self, obj: object) -> None:
        # Reload the instance's attributes from its backing row (re-query).
        backing = self._store._by_type(type(obj)).get(obj.id)  # type: ignore[attr-defined]
        if backing is not None and backing is not obj:
            _sync_state(obj, backing)

    async def execute(self, statement: object) -> FakeResult:
        # Serve the ORM ``select`` queries the orchestrator and the Report
        # helper issue: Experiments for a Project (baseline fan-out), and the
        # Report/Experiment/ExperimentRun lookups in ``persist_report``. The
        # selected entity is introspected off the statement and the ``WHERE``
        # clause is evaluated faithfully by the shared
        # :func:`tests.fake_session.filter_rows`, so the fake serves only the
        # rows satisfying *every* equality predicate — a single ``col == value``
        # or an ``and_``-ed conjunction alike. A query that dropped or mis-scoped
        # a predicate would therefore see fewer rows here, never the whole table.
        entity = statement.column_descriptions[0]["entity"]  # type: ignore[attr-defined]
        rows = filter_rows(
            list(self._store._by_type(entity).values()),
            statement.whereclause,  # type: ignore[attr-defined]
        )
        return FakeResult(rows)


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
    """Records the run ids enqueued without executing them.

    Stands in for the :class:`~app.pipeline.queue.ExperimentQueue` on the paths
    that never fan out (precondition failures, agent timeout/rejection/error):
    those return before any run is enqueued, so :meth:`join` is a no-op the
    orchestrator may still ``await``. Success/verification paths use the real
    queue (see :class:`_VerifyWorkerPool` / :func:`_install_real_queue`).
    """

    def __init__(self) -> None:
        self.enqueued: list[UUID] = []

    async def enqueue(self, run_id: UUID) -> None:
        self.enqueued.append(run_id)

    async def join(self) -> None:
        return None


class _VerifyWorkerPool:
    """A configurable fake worker pool returning per-variant canned metrics.

    Satisfies the :class:`~app.pipeline.containers.WorkerPool` Protocol
    structurally and drives the verify loop deterministically. ``baseline_metrics``
    is returned for every ``baseline`` run. ``fixed_metrics`` is a list of metric
    maps returned to successive ``fixed`` runs *of the same experiment* — the
    first fixed run of an experiment gets entry 0, its first re-run gets entry 1,
    and so on — so a test makes the first fixed run mismatch and a later re-run
    reproduce without having to interleave with the orchestrator. Once an
    experiment's list is exhausted the final entry is reused, modelling a retry
    budget that never reproduces. Variants and per-experiment fixed counts are
    recorded so a test can assert exactly which runs executed.
    """

    def __init__(
        self,
        *,
        baseline_metrics: dict[str, float],
        fixed_metrics: list[dict[str, float]],
    ) -> None:
        self._baseline_metrics = baseline_metrics
        self._fixed_metrics = fixed_metrics
        self._fixed_runs_per_experiment: dict[UUID, int] = {}
        self.variants: list[str] = []

    async def run_experiment(self, run: ExperimentRun, repo_dir: Path) -> ExperimentOutcome:
        """Record ``run``'s variant and return its canned per-variant outcome."""
        self.variants.append(run.variant)
        if run.variant == "baseline":
            metrics = self._baseline_metrics
        else:
            seen = self._fixed_runs_per_experiment.get(run.experiment_id, 0)
            self._fixed_runs_per_experiment[run.experiment_id] = seen + 1
            metrics = self._fixed_metrics[min(seen, len(self._fixed_metrics) - 1)]
        return ExperimentOutcome(
            metrics=dict(metrics), status="succeeded", artifact_ref="artifacts/run.log"
        )


def _install_real_queue(store: _Store, pool: object) -> ExperimentQueue:
    """Start the real ExperimentQueue over the shared store and register ``pool``.

    The queue shares the orchestrator's in-memory store through the already
    patched :func:`app.db.get_session_factory` seam, so a run the orchestrator
    enqueues is executed by the real single consumer and its captured metrics
    land on the same row instance the orchestrator reads back. The returned queue
    is registered as the active provider; the caller starts/stops it.
    """
    providers.use_worker_pool(pool)  # type: ignore[arg-type]
    queue = ExperimentQueue(session_factory=db.get_session_factory)
    providers.use_experiment_queue(queue)
    return queue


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
async def test_fake_session_honors_single_and_conjunction_where_predicates(
    store: _Store,
) -> None:
    """The fake must filter by the ``WHERE`` predicate, not return the whole table.

    The orchestrator/report queries this fake serves rely on the fake returning
    only the rows satisfying the statement's ``WHERE`` clause. This pins that
    guarantee for both a single equality and the ``and_``-ed conjunction the
    internal experiment-submission route uses to scope an Experiment to its
    Project (``Experiment.id == ... AND Experiment.project_id == ...`` — the
    Req 17.3/17.4 trust boundary): an Experiment belonging to a *different*
    Project must NOT be returned by the scoped query. A fake that ignored the
    ``project_id`` predicate (or returned the whole table) would fail here.
    """
    session = _FakeSession(store)
    project_a, project_b = uuid4(), uuid4()
    exp_a = Experiment(project_id=project_a, name="a", number=1)
    exp_b = Experiment(project_id=project_b, name="b", number=1)
    store.experiments[exp_a.id] = exp_a
    store.experiments[exp_b.id] = exp_b

    # Single equality (the baseline fan-out shape): only project A's experiments.
    by_project = await session.execute(select(Experiment).where(Experiment.project_id == project_a))
    assert by_project.scalars().all() == [exp_a]

    # Conjunction scoped to the correct project returns the one matching row.
    scoped = await session.execute(
        select(Experiment).where(
            Experiment.id == exp_a.id,
            Experiment.project_id == project_a,
        )
    )
    assert scoped.scalars().first() is exp_a

    # The SAME experiment id scoped to the WRONG project returns nothing: the
    # conjunction's ``project_id`` predicate is actually enforced.
    mis_scoped = await session.execute(
        select(Experiment).where(
            Experiment.id == exp_a.id,
            Experiment.project_id == project_b,
        )
    )
    assert mis_scoped.scalars().first() is None


@pytest.mark.anyio
async def test_happy_path_drives_submitted_to_completed_and_persists(
    store: _Store, _both_credentials: None
) -> None:
    project, submitter = _seed_project(store)
    runner = FakeAgentRunner()
    providers.use_agent_runner(runner)
    # Baseline and fixed runs reproduce (identical metrics) so the gate passes
    # on the first try with no re-fix retry.
    pool = _VerifyWorkerPool(
        baseline_metrics={"accuracy": 0.90}, fixed_metrics=[{"accuracy": 0.90}]
    )
    queue = _install_real_queue(store, pool)
    queue.start()

    await run_pipeline(project.id, submitter)
    await queue.stop()

    # Status advanced all the way to completed through the legal transitions
    # (submitted → ... → fixing → verifying → completed).
    assert project.status == "completed"

    # The agent was invoked exactly once (no re-fix retry needed) with the paper
    # source ref, the minted per-project token, and the mount path.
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

    # Track A + verify: exactly one baseline run and one fixed run executed for
    # the config_found experiment (Req 13.1, 14.1), both succeeded.
    runs = list(store.runs.values())
    baseline_runs = [r for r in runs if r.variant == "baseline"]
    fixed_runs = [r for r in runs if r.variant == "fixed"]
    assert len(baseline_runs) == 1
    assert len(fixed_runs) == 1
    assert baseline_runs[0].experiment_id == experiments[0].id
    assert fixed_runs[0].experiment_id == experiments[0].id
    assert baseline_runs[0].status == "succeeded"
    assert fixed_runs[0].status == "succeeded"
    assert pool.variants == ["baseline", "fixed"]

    # Track B: the reported Fix_Record persisted (Req 4.3).
    assert len(store.fix_records) == 1
    assert store.fix_records[0].category == "dependencies"
    assert store.fix_records[0].project_id == project.id


@pytest.mark.anyio
async def test_experiment_without_config_found_completes_with_no_runs(
    store: _Store, _both_credentials: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    project, submitter = _seed_project(store)

    # An agent result whose single experiment has no located config and no fixes
    # (Req 4.5: zero fixes persists zero Fix_Records and the DAG continues).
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

    # No config_found experiment → no baseline run and nothing to reproduce, so
    # the gate is vacuously satisfied and the Project completes (Req 14.4).
    assert project.status == "completed"
    assert queue.enqueued == []
    assert store.runs == {}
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


class _RefixAgentRunner:
    """An agent runner that succeeds first, then re-fixes a bounded number of times.

    The first :meth:`run` (the initial agent chain) returns the canned success
    carrying a ``config_found`` experiment. Each subsequent call models the
    verify-loop re-fix seam (the documented re-invocation of ``run``): it returns
    success while ``successful_refixes`` remain, then — if ``error`` was set —
    reports that error to model an **unrecoverable** verification failure. Every
    call is recorded in :attr:`contexts` so a test can assert the exact number of
    agent interactions (one initial + one per retry).
    """

    def __init__(self, *, successful_refixes: int, error: str | None = None) -> None:
        self._successful_refixes = successful_refixes
        self._error = error
        self.contexts: list[AgentContext] = []

    async def run(self, ctx: AgentContext) -> AgentResult:
        self.contexts.append(ctx)
        # contexts now includes this call; the initial run is call #1.
        refix_index = len(self.contexts) - 1
        if refix_index == 0 or refix_index <= self._successful_refixes:
            return _canned_config_found_success()
        return AgentResult(error=self._error)


def _canned_config_found_success() -> AgentResult:
    """A success result with one ``config_found`` experiment and one fix."""
    return AgentResult(
        analysis=AnalysisResultInput(content={"title": "Demo", "experiments": 1}),
        repo_url="https://github.com/acme/demo",
        repository_reference=RepositoryReferenceInput(
            host_url="https://github.com", owner="acme", name="demo"
        ),
        experiments=[ExperimentSpec(name="exp-a", number=1, hyperparameters={}, config_found=True)],
        fix_records=[FixRecordInput(category="dependencies", summary="Pinned a dep.")],
    )


@pytest.mark.anyio
async def test_all_reproduce_first_try_completes_without_retry(
    store: _Store, _both_credentials: None
) -> None:
    project, submitter = _seed_project(store)
    runner = _RefixAgentRunner(successful_refixes=0)
    providers.use_agent_runner(runner)  # type: ignore[arg-type]
    # Fixed metrics match the baseline within tolerance on the first fixed run.
    pool = _VerifyWorkerPool(
        baseline_metrics={"accuracy": 0.80}, fixed_metrics=[{"accuracy": 0.80}]
    )
    queue = _install_real_queue(store, pool)
    queue.start()

    await run_pipeline(project.id, submitter)
    await queue.stop()

    # Reproduced on the first fixed run → completed with no re-fix retry: the
    # agent was invoked exactly once (the initial chain only) (Req 14.2, 14.4).
    assert project.status == "completed"
    assert len(runner.contexts) == 1
    assert pool.variants == ["baseline", "fixed"]


@pytest.mark.anyio
async def test_verify_gate_reads_the_workers_final_metrics_not_stale_state(
    store: _Store, _both_credentials: None
) -> None:
    """The gate compares the WORKER's final metrics, not the stale enqueue state.

    Explicit regression guard for the cross-session stale-read bug. The
    orchestrator creates each ExperimentRun on its own session, so the run lives
    in *that* session's identity map with the enqueue-time state (status
    ``queued``, empty ``{}`` metrics); the queue consumer writes the worker's
    real metrics from a **separate** session onto a distinct backing row. The
    fresh read (``session.refresh``) after the queue joins is what lets the
    orchestrator see the worker's metrics on BOTH the baseline and the fixed run.

    Why a genuine mismatch is the discriminator: with the stale reads, the
    baseline would be read as its empty enqueue-time map, and
    :func:`app.pipeline.verify.reproduced` treats an **empty baseline** as
    vacuously reproduced — so a stale-read gate would (wrongly) pass on the first
    fixed run and never retry, no matter what the worker actually measured. Here
    the worker's real baseline (0.80) and first fixed run (0.50) genuinely
    mismatch, so a *fresh-read* gate must spend exactly one re-fix before the
    re-run reproduces (0.80). This asserts that exact behavior:

    * Pre-fix (stale reads): baseline read as empty → vacuous reproduce → NO
      re-fix (``len(contexts) == 1``, a single ``fixed`` run) → this test FAILS.
    * Post-fix (fresh reads): real 0.50 ≠ 0.80 mismatch → one re-fix → re-run
      reproduces → ``len(contexts) == 2`` and the fixed runs carry the worker's
      real metrics → this test PASSES.
    """
    project, submitter = _seed_project(store)
    runner = _RefixAgentRunner(successful_refixes=DEFAULT_MAX_VERIFY_RETRIES)
    providers.use_agent_runner(runner)  # type: ignore[arg-type]
    # Real baseline 0.80; the first fixed run genuinely mismatches (0.50), the
    # re-run reproduces (0.80). Only a fresh read of the non-empty baseline makes
    # the first comparison a mismatch instead of a vacuous empty-baseline pass.
    pool = _VerifyWorkerPool(
        baseline_metrics={"accuracy": 0.80},
        fixed_metrics=[{"accuracy": 0.50}, {"accuracy": 0.80}],
    )
    queue = _install_real_queue(store, pool)
    queue.start()

    await run_pipeline(project.id, submitter)
    await queue.stop()

    # The gate used the worker's real metrics: the genuine mismatch forced
    # exactly one re-fix, then the re-run reproduced → completed.
    assert project.status == "completed"
    assert len(runner.contexts) == 2
    assert pool.variants == ["baseline", "fixed", "fixed"]
    # The fixed runs carry the worker's real metrics (not the empty enqueue
    # state), so the Report (Task 16) records the real reproduction data: the
    # mismatching first run (0.50) and the reproducing re-run (0.80), both with
    # their worker-captured metrics rather than an empty ``{}``.
    fixed_metrics = [r.metrics for r in store.runs.values() if r.variant == "fixed"]
    assert len(fixed_metrics) == 2
    assert {"accuracy": 0.50} in fixed_metrics
    assert {"accuracy": 0.80} in fixed_metrics
    assert all(r.status == "succeeded" for r in store.runs.values() if r.variant == "fixed")


@pytest.mark.anyio
async def test_mismatch_then_reproduce_within_retries_completes(
    store: _Store, _both_credentials: None
) -> None:
    project, submitter = _seed_project(store)
    # The re-fix succeeds; the second fixed run reproduces.
    runner = _RefixAgentRunner(successful_refixes=DEFAULT_MAX_VERIFY_RETRIES)
    providers.use_agent_runner(runner)  # type: ignore[arg-type]
    # First fixed run mismatches (0.70 vs baseline 0.80, > 2% rtol); after the
    # agent re-fixes, the re-run reproduces (0.80).
    pool = _VerifyWorkerPool(
        baseline_metrics={"accuracy": 0.80},
        fixed_metrics=[{"accuracy": 0.70}, {"accuracy": 0.80}],
    )
    queue = _install_real_queue(store, pool)
    queue.start()

    await run_pipeline(project.id, submitter)
    await queue.stop()

    # Mismatch → one agent re-fix → re-run reproduces → completed (Req 14.3/14.4).
    assert project.status == "completed"
    # The initial chain plus exactly one re-fix interaction.
    assert len(runner.contexts) == 2
    # baseline, first (mismatching) fixed, then the re-run fixed.
    assert pool.variants == ["baseline", "fixed", "fixed"]


@pytest.mark.anyio
async def test_retries_exhausted_without_reproduction_still_completes(
    store: _Store, _both_credentials: None
) -> None:
    project, submitter = _seed_project(store)
    # Every re-fix "succeeds" but never actually fixes reproduction.
    runner = _RefixAgentRunner(successful_refixes=DEFAULT_MAX_VERIFY_RETRIES)
    providers.use_agent_runner(runner)  # type: ignore[arg-type]
    # Every fixed run mismatches (0.50 vs baseline 0.80), so reproduction is
    # never achieved and the retry budget is exhausted.
    pool = _VerifyWorkerPool(
        baseline_metrics={"accuracy": 0.80}, fixed_metrics=[{"accuracy": 0.50}]
    )
    queue = _install_real_queue(store, pool)
    queue.start()

    await run_pipeline(project.id, submitter, max_verify_retries=2)
    await queue.stop()

    # Retries exhausted without reproduction and without an unrecoverable error
    # → still completed, NOT failed (Req 14.4).
    assert project.status == "completed"
    assert project.error_message is None
    # Initial chain + exactly max_verify_retries (2) re-fix interactions.
    assert len(runner.contexts) == 1 + 2
    # One baseline + one initial fixed + one fixed per retry = 1 + 1 + 2.
    assert pool.variants == ["baseline", "fixed", "fixed", "fixed"]
    # The non-reproduction is recorded on the fixed runs (metrics persisted),
    # not surfaced as a failure.
    fixed_runs = [r for r in store.runs.values() if r.variant == "fixed"]
    assert len(fixed_runs) == 3
    assert all(r.metrics == {"accuracy": 0.50} for r in fixed_runs)
    assert all(r.status == "succeeded" for r in fixed_runs)


@pytest.mark.anyio
async def test_unrecoverable_error_during_verification_fails(
    store: _Store, _both_credentials: None
) -> None:
    project, submitter = _seed_project(store)
    # The re-fix reports an error (an unrecoverable verification failure).
    runner = _RefixAgentRunner(
        successful_refixes=0, error="the re-fix broke the build irrecoverably."
    )
    providers.use_agent_runner(runner)  # type: ignore[arg-type]
    # The first fixed run mismatches, triggering the re-fix that errors out.
    pool = _VerifyWorkerPool(
        baseline_metrics={"accuracy": 0.80}, fixed_metrics=[{"accuracy": 0.60}]
    )
    queue = _install_real_queue(store, pool)
    queue.start()

    await run_pipeline(project.id, submitter)
    await queue.stop()

    # An unrecoverable agent error during verification → failed (not completed).
    assert project.status == "failed"
    assert project.error_message is not None
    assert "re-fix" in project.error_message
    # Initial chain + one re-fix interaction that errored.
    assert len(runner.contexts) == 2
    # baseline + the single mismatching fixed run; no further re-run after error.
    assert pool.variants == ["baseline", "fixed"]


@pytest.mark.anyio
async def test_rtol_default_is_honored_in_comparison(
    store: _Store, _both_credentials: None
) -> None:
    project, submitter = _seed_project(store)
    runner = _RefixAgentRunner(successful_refixes=0)
    providers.use_agent_runner(runner)  # type: ignore[arg-type]
    # Baseline 1.00; fixed 1.015 is within the 0.02 default rtol (|Δ|=0.015 <=
    # 0.02*1.00=0.02), so it reproduces on the first try at the default rtol.
    pool = _VerifyWorkerPool(
        baseline_metrics={"accuracy": 1.00}, fixed_metrics=[{"accuracy": 1.015}]
    )
    queue = _install_real_queue(store, pool)
    queue.start()

    await run_pipeline(project.id, submitter)
    await queue.stop()

    # Within the default rtol → reproduced → completed with no retry.
    assert project.status == "completed"
    assert len(runner.contexts) == 1
    assert pool.variants == ["baseline", "fixed"]


@pytest.mark.anyio
async def test_custom_rtol_tightens_the_gate(store: _Store, _both_credentials: None) -> None:
    project, submitter = _seed_project(store)
    runner = _RefixAgentRunner(successful_refixes=5)
    providers.use_agent_runner(runner)  # type: ignore[arg-type]
    # Fixed 1.015 vs baseline 1.00 is within the default 0.02 but outside a
    # tightened rtol of 0.001, so a custom rtol forces a mismatch and a retry.
    pool = _VerifyWorkerPool(
        baseline_metrics={"accuracy": 1.00},
        fixed_metrics=[{"accuracy": 1.015}, {"accuracy": 1.00}],
    )
    queue = _install_real_queue(store, pool)
    queue.start()

    await run_pipeline(project.id, submitter, rtol=0.001)
    await queue.stop()

    # The tightened rtol rejects the first fixed run, so the agent re-fixes and
    # the re-run (exact match) reproduces → completed.
    assert project.status == "completed"
    assert len(runner.contexts) == 2
    assert pool.variants == ["baseline", "fixed", "fixed"]


def test_default_max_verify_retries_is_a_positive_int() -> None:
    # The verify-loop retry budget is a configurable positive integer (Req 14.3).
    assert isinstance(DEFAULT_MAX_VERIFY_RETRIES, int)
    assert DEFAULT_MAX_VERIFY_RETRIES > 0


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


# --- Task 16.1: Report persistence at terminal states ------------------------


@pytest.mark.anyio
async def test_completed_persists_exactly_one_report_with_reproduced(
    store: _Store, _both_credentials: None
) -> None:
    """A completed Project persists one Report listing the reproduced experiment.

    The single ``config_found`` experiment reproduces on the first fixed run, so
    its id is in ``reproduced`` and ``not_reproduced`` is empty; the cleaned repo
    URL is recorded and ``rejected_for_resources`` is False (Req 16.1, 16.2).
    """
    project, submitter = _seed_project(store)
    providers.use_agent_runner(FakeAgentRunner())
    pool = _VerifyWorkerPool(
        baseline_metrics={"accuracy": 0.90}, fixed_metrics=[{"accuracy": 0.90}]
    )
    queue = _install_real_queue(store, pool)
    queue.start()

    await run_pipeline(project.id, submitter)
    await queue.stop()

    assert project.status == "completed"
    reports = list(store.reports.values())
    assert len(reports) == 1
    report = reports[0]
    assert report.project_id == project.id
    experiment_id = next(iter(store.experiments))
    assert report.reproduced == [experiment_id]
    assert report.not_reproduced == []
    assert report.repo_url == "https://github.com/acme/demo"
    assert report.rejected_for_resources is False
    assert report.rejection_reason is None
    assert "1 of 1 experiment(s) reproduced" in report.summary


@pytest.mark.anyio
async def test_completed_report_reproduced_reflects_final_fixed_run_not_a_stale_one(
    store: _Store, _both_credentials: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The completed Report's reproduced set equals the verify gate's verdict.

    Regression guard for the whole-second ``created_at`` tie bug (Req 16.2). The
    single ``config_found`` experiment's FIRST fixed run mismatches (0.50 vs
    baseline 0.80), triggering one re-fix, and the SECOND fixed run reproduces
    (0.80), so the Project completes *because* the final attempt reproduced. Both
    fixed runs are stamped with the same whole-second ``created_at`` (:func:`utc_now`
    truncates to seconds and the retries fire within the same second), and the
    fake store returns runs in insertion order — the mismatching 0.50 run first.

    Under the OLD read-back code, ``persist_report`` loaded both fixed runs and
    picked "the latest" via ``max(..., key=created_at)``; with the timestamps
    tied, ``max`` returns the FIRST element — the stale 0.50 run — so the
    experiment was wrongly recorded in ``not_reproduced``, contradicting the gate
    that completed the Project. The fix threads the gate's final verdict into the
    Report, so the experiment is in ``reproduced`` regardless of run ordering or
    timestamp ties.
    """
    project, submitter = _seed_project(store)

    # Freeze ExperimentRun.created_at to a single instant so both fixed runs are
    # provably tied (not merely "likely in the same second"): this is the exact
    # whole-second collision utc_now() produces for same-second retries, made
    # deterministic so the test cannot flake on a second-boundary crossing.
    frozen = datetime(2026, 1, 1, tzinfo=UTC)
    monkeypatch.setattr(ExperimentRun.model_fields["created_at"], "default_factory", lambda: frozen)

    providers.use_agent_runner(_RefixAgentRunner(successful_refixes=DEFAULT_MAX_VERIFY_RETRIES))
    # baseline 0.80; first fixed run 0.50 (mismatch → retry); second 0.80 (reproduces).
    pool = _VerifyWorkerPool(
        baseline_metrics={"accuracy": 0.80},
        fixed_metrics=[{"accuracy": 0.50}, {"accuracy": 0.80}],
    )
    queue = _install_real_queue(store, pool)
    queue.start()

    await run_pipeline(project.id, submitter)
    await queue.stop()

    # Completed because the second fixed run reproduced after one re-fix.
    assert project.status == "completed"
    assert pool.variants == ["baseline", "fixed", "fixed"]

    # Both fixed runs exist, share an identical whole-second created_at (so a
    # timestamp "latest" selection is genuinely ambiguous), and the mismatching
    # 0.50 run is returned first by the store — exactly what would trip the old
    # tie-broken max() toward the stale run.
    fixed_runs = [r for r in store.runs.values() if r.variant == "fixed"]
    assert len(fixed_runs) == 2
    assert fixed_runs[0].metrics == {"accuracy": 0.50}
    assert fixed_runs[1].metrics == {"accuracy": 0.80}
    assert fixed_runs[0].created_at == fixed_runs[1].created_at

    # The Report reflects the gate's verdict: the experiment reproduced (its
    # FINAL fixed run reproduced), so it is in ``reproduced``, NOT in
    # ``not_reproduced``.
    reports = list(store.reports.values())
    assert len(reports) == 1
    experiment_id = next(iter(store.experiments))
    assert reports[0].reproduced == [experiment_id]
    assert reports[0].not_reproduced == []
    assert "1 of 1 experiment(s) reproduced" in reports[0].summary


@pytest.mark.anyio
async def test_completed_report_records_non_reproduction_when_retries_exhausted(
    store: _Store, _both_credentials: None
) -> None:
    """A completed-but-unreproduced Project lists the experiment in not_reproduced.

    Every fixed run mismatches the baseline, so retries are exhausted and the
    Project still completes (Req 14.4); the Report records the experiment id in
    ``not_reproduced`` (and ``reproduced`` empty), derived from the persisted
    fixed-vs-baseline runs (Req 16.2).
    """
    project, submitter = _seed_project(store)
    providers.use_agent_runner(_RefixAgentRunner(successful_refixes=DEFAULT_MAX_VERIFY_RETRIES))
    pool = _VerifyWorkerPool(
        baseline_metrics={"accuracy": 0.80}, fixed_metrics=[{"accuracy": 0.50}]
    )
    queue = _install_real_queue(store, pool)
    queue.start()

    await run_pipeline(project.id, submitter, max_verify_retries=1)
    await queue.stop()

    assert project.status == "completed"
    reports = list(store.reports.values())
    assert len(reports) == 1
    experiment_id = next(iter(store.experiments))
    assert reports[0].reproduced == []
    assert reports[0].not_reproduced == [experiment_id]
    assert reports[0].rejected_for_resources is False
    assert "0 of 1 experiment(s) reproduced" in reports[0].summary


@pytest.mark.anyio
async def test_failed_persists_one_report_with_empty_reproduction(
    store: _Store, _both_credentials: None
) -> None:
    """A failed Project (agent error before verification) persists one Report.

    No fixed runs exist, so both reproduction lists are empty and
    ``rejected_for_resources`` is False (the failure is not a resource gap);
    the one Report is still persisted at the terminal state (Req 16.1).
    """
    project, submitter = _seed_project(store)
    providers.use_agent_runner(FakeAgentRunner(error="malformed analysis"))
    queue = _FakeQueue()
    providers.use_experiment_queue(queue)  # type: ignore[arg-type]

    await run_pipeline(project.id, submitter)

    assert project.status == "failed"
    reports = list(store.reports.values())
    assert len(reports) == 1
    assert reports[0].project_id == project.id
    assert reports[0].reproduced == []
    assert reports[0].not_reproduced == []
    assert reports[0].rejected_for_resources is False
    assert reports[0].rejection_reason is None
    assert "failed" in reports[0].summary


@pytest.mark.anyio
async def test_agent_rejected_persists_report_flagging_resources(
    store: _Store, _both_credentials: None
) -> None:
    """An agent-rejected Project persists a Report flagged rejected_for_resources.

    The agent reports a capability gap, so the Report records
    ``rejected_for_resources`` True with the ``rejection_reason`` (Req 16.3) and
    empty reproduction lists (no runs executed).
    """
    reason = "Experiments require a GPU; too heavy for the demo."
    project, submitter = _seed_project(store)
    providers.use_agent_runner(FakeAgentRunner(rejection_reason=reason))
    queue = _FakeQueue()
    providers.use_experiment_queue(queue)  # type: ignore[arg-type]

    await run_pipeline(project.id, submitter)

    assert project.status == "rejected"
    reports = list(store.reports.values())
    assert len(reports) == 1
    assert reports[0].rejected_for_resources is True
    assert reports[0].rejection_reason == reason
    assert reports[0].reproduced == []
    assert reports[0].not_reproduced == []
    assert reason in reports[0].summary


@pytest.mark.anyio
async def test_persist_report_fallback_classifies_runs_when_no_verdict_given(
    store: _Store, _both_credentials: None
) -> None:
    """Without a gate verdict, the Report is derived from the persisted runs.

    The no-verdict fallback (used by the ``failed`` / ``rejected`` / queue
    cap-breach terminals, which ran no verification gate) reads the persisted
    ExperimentRuns back and classifies each Experiment with both a ``baseline``
    and a ``fixed`` run via the per-metric comparison. This covers both sides of
    that read-back: a reproducing pair lands in ``reproduced`` and a mismatching
    pair in ``not_reproduced``. (On the ``completed`` path the orchestrator
    threads its gate verdict instead, so this read-back is the fallback only.)
    """
    project, submitter = _seed_project(store)
    # A failed Project that — defensively — has persisted baseline+fixed pairs:
    # one experiment reproduces (0.80 vs 0.80), the other does not (0.50 vs 0.80).
    project.status = "failed"
    repro_exp = Experiment(project_id=project.id, name="repro", number=1, config_found=True)
    miss_exp = Experiment(project_id=project.id, name="miss", number=2, config_found=True)
    store.experiments[repro_exp.id] = repro_exp
    store.experiments[miss_exp.id] = miss_exp
    for experiment, fixed_value in ((repro_exp, 0.80), (miss_exp, 0.50)):
        baseline = ExperimentRun(
            experiment_id=experiment.id,
            variant="baseline",
            status="succeeded",
            metrics={"accuracy": 0.80},
        )
        fixed = ExperimentRun(
            experiment_id=experiment.id,
            variant="fixed",
            status="succeeded",
            metrics={"accuracy": fixed_value},
        )
        store.runs[baseline.id] = baseline
        store.runs[fixed.id] = fixed

    async with db.get_session_factory()() as session:
        reloaded = await session.get(Project, project.id)
        assert reloaded is not None
        await persist_report(reloaded, session)

    reports = list(store.reports.values())
    assert len(reports) == 1
    assert reports[0].reproduced == [repro_exp.id]
    assert reports[0].not_reproduced == [miss_exp.id]
    assert reports[0].rejected_for_resources is False
    assert "1 of 2 experiment(s) reproduced" in reports[0].summary


@pytest.mark.anyio
async def test_persist_report_is_idempotent_never_creates_a_second(
    store: _Store, _both_credentials: None
) -> None:
    """Calling the Report helper twice persists exactly one Report (Req 16.1).

    Guards the exactly-one guarantee: a path that could be reached twice (e.g. a
    late queue breach after the orchestrator already finalized) must not create a
    second Report. The second call detects the existing Report and returns early.
    """
    project, submitter = _seed_project(store)
    providers.use_agent_runner(FakeAgentRunner())
    pool = _VerifyWorkerPool(
        baseline_metrics={"accuracy": 0.90}, fixed_metrics=[{"accuracy": 0.90}]
    )
    queue = _install_real_queue(store, pool)
    queue.start()

    await run_pipeline(project.id, submitter)
    await queue.stop()

    assert len(store.reports) == 1
    # A second finalization (modelling a duplicate terminal hand-off) must not
    # create a second Report.
    async with db.get_session_factory()() as session:
        reloaded = await session.get(Project, project.id)
        assert reloaded is not None
        await persist_report(reloaded, session)

    assert len(store.reports) == 1


@pytest.mark.anyio
async def test_baseline_cap_breach_ends_rejected_not_completed(
    store: _Store, _both_credentials: None
) -> None:
    """A baseline cap breach drives the Project to ``rejected``, never ``completed``.

    Cross-session staleness regression guard. The baseline fan-out runs on the
    real :class:`~app.pipeline.queue.ExperimentQueue`, and the worker pool trips
    the per-experiment cap (``cap_exceeded=True``) on the baseline run. The queue
    consumer — in its OWN per-run session — correctly commits ``fixing →
    rejected`` on the Project and persists the one resource-rejection Report.

    The orchestrator holds the Project in its long-lived session's identity map
    with ``expire_on_commit=False``, so its in-memory ``project.status`` is still
    the stale ``fixing`` after the queue joins. ``_drive`` must therefore refresh
    the Project from the DB and short-circuit when the queue already drove it to
    a terminal state, rather than treating the stale ``fixing`` as a legal
    ``fixing → verifying`` edge and carrying the Project on to ``completed``.

    * Pre-fix (no Project refresh): the stale ``fixing`` is read, ``_verify``
      advances ``fixing → verifying → completed`` and clobbers the queue's
      committed ``rejected`` — the Project wrongly ends ``completed`` and this
      test FAILS.
    * Post-fix (refresh + terminal short-circuit): the orchestrator observes the
      queue-committed ``rejected`` and returns without touching it — the Project
      ends ``rejected`` with exactly one ``rejected_for_resources`` Report and
      this test PASSES.
    """
    project, submitter = _seed_project(store)
    providers.use_agent_runner(FakeAgentRunner())
    # The baseline run trips the per-experiment cap, so the queue consumer routes
    # the Project down the ``fixing → rejected`` guard path in its own session.
    pool = FakeWorkerPool(cap_exceeded=True)
    queue = _install_real_queue(store, pool)
    queue.start()

    await run_pipeline(project.id, submitter)
    await queue.stop()

    # The queue's cap breach is the terminal outcome; the orchestrator must not
    # override the committed ``rejected`` by driving the stale-``fixing`` Project
    # on to ``completed``.
    assert project.status == "rejected"
    assert project.rejection_reason is not None
    assert "resource cap" in project.rejection_reason
    # The baseline run executed exactly once and was recorded failed.
    assert len(pool.runs) == 1
    assert pool.runs[0].variant == "baseline"
    baseline_runs = [r for r in store.runs.values() if r.variant == "baseline"]
    assert len(baseline_runs) == 1
    assert baseline_runs[0].status == "failed"
    # No ``fixed`` runs were ever enqueued: verification was short-circuited.
    assert [r for r in store.runs.values() if r.variant == "fixed"] == []
    # Exactly one Report persisted, flagged as a resource rejection (Req 16.3).
    reports = list(store.reports.values())
    assert len(reports) == 1
    assert reports[0].project_id == project.id
    assert reports[0].rejected_for_resources is True
    assert reports[0].rejection_reason == project.rejection_reason
    assert "Project rejected for resources" in reports[0].summary
