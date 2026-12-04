"""Deterministic tests for the serialized experiment queue (Tasks 14.1, 14.2).

These drive :class:`app.pipeline.queue.ExperimentQueue` end to end without
Postgres and without real sleeping. A small in-memory fake session store stands
in for the async session the consumer opens per run (substituted through the
queue's ``session_factory`` seam), and the Task 13 :class:`FakeWorkerPool`
(including its ``cap_exceeded`` mode) plus a delaying worker pool exercise the
happy, cap-exceeded, and wall-clock-timeout paths. Completion is awaited through
the queue's :meth:`~app.pipeline.queue.ExperimentQueue.join` rather than a
sleep, and the strictly-sequential invariant (Property 8) is asserted with a
worker pool that fails if ever entered concurrently.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import TracebackType
from uuid import UUID, uuid4

import pytest
from sqlmodel import select

from app.models import Experiment, ExperimentRun, Project, Report
from app.pipeline import providers
from app.pipeline.containers import ExperimentOutcome
from app.pipeline.queue import (
    DEFAULT_EXPERIMENT_MEMORY_MB,
    DEFAULT_EXPERIMENT_WALLCLOCK_SECONDS,
    ExperimentQueue,
)
from tests.fake_session import FakeResult, filter_rows
from tests.fakes import FakeWorkerPool


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


class _Store:
    """An in-memory stand-in for the database, keyed by model type then id."""

    def __init__(self) -> None:
        self.runs: dict[UUID, ExperimentRun] = {}
        self.experiments: dict[UUID, Experiment] = {}
        self.projects: dict[UUID, Project] = {}
        self.reports: dict[UUID, Report] = {}

    def _table(self, model: type) -> dict[UUID, object]:
        if model is ExperimentRun:
            return self.runs  # type: ignore[return-value]
        if model is Experiment:
            return self.experiments  # type: ignore[return-value]
        if model is Report:
            return self.reports  # type: ignore[return-value]
        return self.projects  # type: ignore[return-value]


class _FakeSession:
    """A fake async session backed by a shared :class:`_Store`.

    ``execute(select(...))`` honours the statement's ``WHERE`` predicate
    faithfully through the shared :func:`tests.fake_session.filter_rows`: it
    returns only the backing rows that satisfy *every* equality in the clause
    (a single ``col == value`` or an ``and_``-ed conjunction), exactly as a real
    database would, so a query that mis-scoped or dropped a predicate would be
    caught here rather than passing against the whole table. This fake keeps the
    queue unit tests' single-session-per-run model: it has no identity map and
    mutates the shared store rows in place (``get`` returns the stored instance,
    ``commit``/``refresh`` are no-ops), which is the semantics those tests rely
    on and is intentionally simpler than the identity-map fakes in
    :mod:`tests.test_orchestrator` / :mod:`tests.e2e_support`.
    """

    def __init__(self, store: _Store) -> None:
        self._store = store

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
        return self._store._table(model).get(ident)

    def add(self, obj: object) -> None:
        # Persist Reports (written by the cap-breach Report helper) so a test can
        # assert exactly one Report landed; other adds are tracked implicitly via
        # the shared store rows the queue mutates in place.
        if isinstance(obj, Report):
            self._store.reports[obj.id] = obj

    async def commit(self) -> None:
        return None

    async def refresh(self, obj: object) -> None:
        return None

    async def execute(self, statement: object) -> FakeResult:
        # Serve the ORM ``select`` queries ``persist_report`` issues (the Report
        # existence check and the Experiment/ExperimentRun lookups). The selected
        # entity is introspected off the statement and the ``WHERE`` clause is
        # evaluated faithfully by the shared
        # :func:`tests.fake_session.filter_rows`, so only the rows satisfying
        # *every* equality predicate are returned — a single ``col == value`` or
        # an ``and_``-ed conjunction alike. A query that dropped a scoping
        # predicate would therefore see fewer rows here, never the whole table.
        entity = statement.column_descriptions[0]["entity"]  # type: ignore[attr-defined]
        rows = filter_rows(
            list(self._store._table(entity).values()),
            statement.whereclause,  # type: ignore[attr-defined]
        )
        return FakeResult(rows)


class _FakeSessionFactory:
    """A callable standing in for :func:`app.db.get_session_factory`.

    The queue calls ``session_factory()()`` — the outer call returns this
    sessionmaker-like object, the inner call returns a fresh session — so this
    object is both returned by the seam and callable to produce a session.
    """

    def __init__(self, store: _Store) -> None:
        self._store = store

    def __call__(self) -> _FakeSession:
        return _FakeSession(self._store)


def _factory_seam(store: _Store):
    """Return a zero-arg callable the queue uses as its session factory seam."""
    sessionmaker = _FakeSessionFactory(store)

    def seam() -> _FakeSessionFactory:
        return sessionmaker

    return seam


def _seed_run(store: _Store, *, status: str = "running") -> ExperimentRun:
    """Create a Project/Experiment/ExperimentRun chain in the store and return the run."""
    project = Project(
        name="demo",
        team_id=uuid4(),
        paper_id=uuid4(),
        created_by_user_id=uuid4(),
        status=status,  # type: ignore[arg-type]
    )
    experiment = Experiment(project_id=project.id, name="exp", number=1)
    run = ExperimentRun(experiment_id=experiment.id, variant="baseline", status="queued")
    store.projects[project.id] = project
    store.experiments[experiment.id] = experiment
    store.runs[run.id] = run
    return run


def _make_queue(store: _Store, pool: object, **kwargs: object) -> ExperimentQueue:
    """Build a queue bound to the fake session factory and register ``pool``."""
    providers.use_worker_pool(pool)  # type: ignore[arg-type]
    return ExperimentQueue(session_factory=_factory_seam(store), **kwargs)  # type: ignore[arg-type]


@pytest.fixture(autouse=True)
def _reset_providers():
    yield
    providers.reset_providers()


@pytest.mark.anyio
async def test_fake_session_honors_single_and_conjunction_where_predicates() -> None:
    """The fake must filter by the ``WHERE`` predicate, not return the whole table.

    This pins the representativeness guarantee the fake exists to provide: a
    ``select`` must yield only the rows satisfying the clause, for both a single
    equality and the ``and_``-ed conjunction the internal experiment-submission
    route uses to scope an Experiment to its Project
    (``Experiment.id == ... AND Experiment.project_id == ...`` — the Req 17.3/17.4
    trust boundary). An Experiment belonging to a *different* Project must NOT be
    returned by the scoped query, so a fake that ignored ``project_id`` (or
    returned the whole table) would fail this test.
    """
    store = _Store()
    project_a, project_b = uuid4(), uuid4()
    exp_a = Experiment(project_id=project_a, name="a", number=1)
    exp_b = Experiment(project_id=project_b, name="b", number=1)
    # An Experiment in project B that happens to share exp_a's project-less id
    # space: only the project scoping distinguishes the two queries below.
    store.experiments[exp_a.id] = exp_a
    store.experiments[exp_b.id] = exp_b
    session = _FakeSession(store)

    # Single equality: only exp_a matches ``id == exp_a.id``.
    single = await session.execute(select(Experiment).where(Experiment.id == exp_a.id))
    assert single.scalars().all() == [exp_a]

    # Conjunction scoped to the correct project returns the one matching row.
    scoped = await session.execute(
        select(Experiment).where(
            Experiment.id == exp_a.id,
            Experiment.project_id == project_a,
        )
    )
    assert scoped.scalars().all() == [exp_a]

    # The SAME experiment id scoped to the WRONG project returns nothing: the
    # conjunction's ``project_id`` predicate is actually enforced. A fake that
    # dropped that predicate would wrongly return exp_a here.
    mis_scoped = await session.execute(
        select(Experiment).where(
            Experiment.id == exp_a.id,
            Experiment.project_id == project_b,
        )
    )
    assert mis_scoped.scalars().first() is None

    # And a run lookup by experiment never leaks another experiment's runs.
    run_a = ExperimentRun(experiment_id=exp_a.id, variant="baseline", status="queued")
    run_b = ExperimentRun(experiment_id=exp_b.id, variant="baseline", status="queued")
    store.runs[run_a.id] = run_a
    store.runs[run_b.id] = run_b
    run_result = await session.execute(
        select(ExperimentRun).where(ExperimentRun.experiment_id == exp_a.id)
    )
    assert run_result.scalars().all() == [run_a]


def test_defaults_are_one_hour_and_a_memory_ceiling() -> None:
    assert DEFAULT_EXPERIMENT_WALLCLOCK_SECONDS == 3600.0
    assert DEFAULT_EXPERIMENT_MEMORY_MB > 0


@pytest.mark.anyio
async def test_happy_path_captures_metrics_status_and_artifact() -> None:
    store = _Store()
    run = _seed_run(store)
    pool = FakeWorkerPool()
    queue = _make_queue(store, pool)

    queue.start()
    await queue.enqueue(run.id)
    await queue.join()
    await queue.stop()

    # The outcome was captured onto the persisted run (Req 13.2).
    assert run.status == "succeeded"
    assert run.metrics == {"accuracy": 0.90}
    assert run.artifact_ref == "artifacts/exp.log"
    assert run.finished_at is not None
    # The worker pool was driven exactly once, with the run marked running first.
    assert pool.runs == [run]
    # The owning Project was not rejected on a clean run.
    experiment = store.experiments[run.experiment_id]
    assert store.projects[experiment.project_id].status == "running"


@pytest.mark.anyio
async def test_cap_exceeded_outcome_rejects_the_project() -> None:
    store = _Store()
    run = _seed_run(store)
    queue = _make_queue(store, FakeWorkerPool(cap_exceeded=True))

    queue.start()
    await queue.enqueue(run.id)
    await queue.join()
    await queue.stop()

    # The terminal run status/metrics are still persisted (Req 13.2)...
    assert run.status == "failed"
    assert run.finished_at is not None
    # ...and the Project moved to rejected with a reason, not failed (Req 15.2).
    project = store.projects[store.experiments[run.experiment_id].project_id]
    assert project.status == "rejected"
    assert project.rejection_reason is not None
    assert "resource cap" in project.rejection_reason

    # Reaching the ``rejected`` terminal via the cap breach persists exactly one
    # Report flagged rejected_for_resources with the rejection_reason (Req 16.1,
    # 16.3). The breached ``baseline`` run has no ``fixed`` counterpart, so there
    # is no reproduction comparison and both lists are empty.
    reports = list(store.reports.values())
    assert len(reports) == 1
    assert reports[0].project_id == project.id
    assert reports[0].rejected_for_resources is True
    assert reports[0].rejection_reason == project.rejection_reason
    assert reports[0].reproduced == []
    assert reports[0].not_reproduced == []


@pytest.mark.anyio
async def test_cap_breach_after_terminal_persists_no_report() -> None:
    """A cap breach that cannot legally transition (already terminal) persists no Report.

    Under the collapsed status model ``running → rejected`` is legal, so a normal
    cap breach rejects the Project. But a run can finish *late*, after the Project
    already reached a terminal state (e.g. the agent wrote its report, or an
    earlier run already rejected it); ``rejected`` is not a legal successor of an
    absorbing terminal, so the guard skips the transition — the Project stays in
    its terminal state, the breach reason is recorded, and no second Report is
    persisted here.
    """
    store = _Store()
    run = _seed_run(store, status="completed")
    queue = _make_queue(store, FakeWorkerPool(cap_exceeded=True))

    queue.start()
    await queue.enqueue(run.id)
    await queue.join()
    await queue.stop()

    project = store.projects[store.experiments[run.experiment_id].project_id]
    # Illegal transition skipped: still completed, reason recorded, no Report.
    assert project.status == "completed"
    assert project.rejection_reason is not None
    assert store.reports == {}


@pytest.mark.anyio
async def test_wallclock_timeout_rejects_the_project() -> None:
    store = _Store()
    run = _seed_run(store)

    class _HangingPool:
        async def run_experiment(self, run: ExperimentRun, repo_dir: Path) -> ExperimentOutcome:
            await asyncio.Event().wait()  # never resolves
            raise AssertionError  # pragma: no cover

    # A tiny wall-clock cap makes the timeout fire immediately — no real sleeping.
    queue = _make_queue(store, _HangingPool(), wallclock_seconds=0.01)

    queue.start()
    await queue.enqueue(run.id)
    await queue.join()
    await queue.stop()

    project = store.projects[store.experiments[run.experiment_id].project_id]
    assert project.status == "rejected"
    assert project.rejection_reason is not None
    assert "wall-clock cap" in project.rejection_reason


@pytest.mark.anyio
async def test_cap_breach_after_terminal_does_not_crash_and_records_reason() -> None:
    """A late cap breach on an already-terminal Project must not crash the consumer.

    A terminal (``completed``) Project has no legal ``rejected`` successor, so the
    guard must skip the transition (leaving the status unchanged) while still
    recording the rejection_reason, and a subsequently enqueued run must still
    process — proving the single consumer survived the illegal-transition path.
    """
    store = _Store()
    breached = _seed_run(store, status="completed")
    follow_up = _seed_run(store, status="running")

    class _CapThenCleanPool:
        """Caps the first run (the late breach), succeeds afterwards."""

        def __init__(self) -> None:
            self.calls = 0

        async def run_experiment(self, run: ExperimentRun, repo_dir: Path) -> ExperimentOutcome:
            self.calls += 1
            if self.calls == 1:
                return ExperimentOutcome(status="failed", cap_exceeded=True)
            return ExperimentOutcome(
                metrics={"accuracy": 0.9}, status="succeeded", artifact_ref="artifacts/ok.log"
            )

    queue = _make_queue(store, _CapThenCleanPool())

    queue.start()
    await queue.enqueue(breached.id)
    await queue.enqueue(follow_up.id)
    await queue.join()
    await queue.stop()

    # The breached run is still stamped terminal, but the Project was NOT
    # illegally transitioned — it stays ``completed`` — yet the breach reason is
    # recorded and committed.
    assert breached.status == "failed"
    breached_project = store.projects[store.experiments[breached.experiment_id].project_id]
    assert breached_project.status == "completed"
    assert breached_project.rejection_reason is not None
    assert "resource cap" in breached_project.rejection_reason

    # The subsequent run still ran to completion: the consumer survived.
    assert follow_up.status == "succeeded"


@pytest.mark.anyio
async def test_worker_raising_non_timeout_does_not_crash_the_consumer() -> None:
    """A worker raising a non-TimeoutError error is contained to that run.

    The consumer must survive, a subsequently enqueued run must still run to
    completion, and stop()/join() must not hang on the errored item.
    """
    store = _Store()
    boom = _seed_run(store)
    follow_up = _seed_run(store)

    class _RaisingThenCleanPool:
        """Raises a non-timeout error on the first run, succeeds afterwards."""

        def __init__(self) -> None:
            self.calls = 0

        async def run_experiment(self, run: ExperimentRun, repo_dir: Path) -> ExperimentOutcome:
            self.calls += 1
            if self.calls == 1:
                raise RuntimeError("worker blew up")
            return ExperimentOutcome(
                metrics={"accuracy": 0.5}, status="succeeded", artifact_ref="artifacts/ok.log"
            )

    pool = _RaisingThenCleanPool()
    queue = _make_queue(store, pool)

    queue.start()
    await queue.enqueue(boom.id)
    await queue.enqueue(follow_up.id)
    await queue.join()
    await queue.stop()

    assert pool.calls == 2
    # The errored run is failed, not left running for the agent to wait on.
    assert boom.status == "failed"
    assert boom.finished_at is not None
    # The subsequent run completed, proving the consumer survived the exception.
    assert follow_up.status == "succeeded"


@pytest.mark.anyio
async def test_session_commit_raising_does_not_crash_the_consumer() -> None:
    """A session whose commit raises must not permanently kill the consumer.

    The first run opens a session whose ``commit`` raises; the consumer must
    contain that error and keep processing a subsequently enqueued run, which
    opens a healthy session and runs to completion.
    """
    store = _Store()
    bad = _seed_run(store)
    good = _seed_run(store)

    class _CommitRaisingSession(_FakeSession):
        async def commit(self) -> None:
            raise RuntimeError("commit failed")

    class _FlakyFactory:
        """First produced session raises on commit; later ones are healthy."""

        def __init__(self, store: _Store) -> None:
            self._store = store
            self.produced = 0

        def __call__(self):
            self.produced += 1
            if self.produced == 1:
                return _CommitRaisingSession(self._store)
            return _FakeSession(self._store)

    flaky = _FlakyFactory(store)

    def seam():
        return flaky

    providers.use_worker_pool(FakeWorkerPool())  # type: ignore[arg-type]
    queue = ExperimentQueue(session_factory=seam)  # type: ignore[arg-type]

    queue.start()
    await queue.enqueue(bad.id)
    await queue.enqueue(good.id)
    await queue.join()
    await queue.stop()

    # The second, healthy run completed: the consumer survived the commit error.
    # (the bad run opened one session; the good run opens one before and one after the worker)
    assert flaky.produced == 3
    assert good.status == "succeeded"


@pytest.mark.anyio
async def test_timeout_stamps_the_run_terminal_in_addition_to_rejecting() -> None:
    """A wall-clock timeout stamps the run terminal (failed + finished_at).

    The Project is in ``running`` so the transition to ``rejected`` is legal and
    still happens; additionally the timed-out run must not be left in
    ``running`` (its run status) — it is stamped ``failed`` with ``finished_at``
    set.
    """
    store = _Store()
    run = _seed_run(store, status="running")

    class _HangingPool:
        async def run_experiment(self, run: ExperimentRun, repo_dir: Path) -> ExperimentOutcome:
            await asyncio.Event().wait()  # never resolves
            raise AssertionError  # pragma: no cover

    queue = _make_queue(store, _HangingPool(), wallclock_seconds=0.01)

    queue.start()
    await queue.enqueue(run.id)
    await queue.join()
    await queue.stop()

    # The timed-out run is stamped terminal, not left stuck in ``running``.
    assert run.status == "failed"
    assert run.finished_at is not None
    # And the ``running`` Project still legally reached ``rejected``.
    project = store.projects[store.experiments[run.experiment_id].project_id]
    assert project.status == "rejected"
    assert project.rejection_reason is not None
    assert "wall-clock cap" in project.rejection_reason


@pytest.mark.anyio
async def test_runs_execute_strictly_sequentially() -> None:
    store = _Store()
    runs = [_seed_run(store) for _ in range(4)]

    class _SequentialGuardPool:
        """Fails if ever entered concurrently; records completion order."""

        def __init__(self) -> None:
            self.active = 0
            self.order: list[UUID] = []

        async def run_experiment(self, run: ExperimentRun, repo_dir: Path) -> ExperimentOutcome:
            self.active += 1
            assert self.active == 1, "two runs were running at once"
            # Yield control so a buggy (concurrent) queue would overlap here.
            await asyncio.sleep(0)
            self.order.append(run.id)
            self.active -= 1
            return ExperimentOutcome(metrics={}, status="succeeded")

    pool = _SequentialGuardPool()
    queue = _make_queue(store, pool)

    queue.start()
    for run in runs:
        await queue.enqueue(run.id)
    await queue.join()
    await queue.stop()

    # Exactly one at a time, and processed in enqueue order (Property 8, Req 13.3).
    assert pool.order == [run.id for run in runs]
    assert all(store.runs[run.id].status == "succeeded" for run in runs)


@pytest.mark.anyio
async def test_parallel_workers_overlap_up_to_their_count() -> None:
    store = _Store()
    runs = [_seed_run(store) for _ in range(4)]

    class _OverlapPool:
        """Records the peak number of runs executing at once."""

        def __init__(self) -> None:
            self.active = 0
            self.peak = 0

        async def run_experiment(self, run: ExperimentRun, repo_dir: Path) -> ExperimentOutcome:
            self.active += 1
            self.peak = max(self.peak, self.active)
            await asyncio.sleep(0.01)
            self.active -= 1
            return ExperimentOutcome(metrics={}, status="succeeded")

    pool = _OverlapPool()
    queue = _make_queue(store, pool, workers=2)
    queue.start()
    for run in runs:
        await queue.enqueue(run.id)
    await queue.join()
    await queue.stop()

    assert pool.peak == 2
    assert all(store.runs[run.id].status == "succeeded" for run in runs)


def test_workers_must_be_positive() -> None:
    with pytest.raises(ValueError, match="at least 1"):
        ExperimentQueue(workers=0)


@pytest.mark.anyio
async def test_unknown_run_id_is_skipped() -> None:
    store = _Store()
    pool = FakeWorkerPool()
    queue = _make_queue(store, pool)

    queue.start()
    await queue.enqueue(uuid4())  # no such run row
    await queue.join()
    await queue.stop()

    # Nothing was executed and the queue did not hang.
    assert pool.runs == []


@pytest.mark.anyio
async def test_worker_receives_the_per_project_workspace(tmp_path: Path) -> None:
    store = _Store()
    run = _seed_run(store)
    project_id = store.experiments[run.experiment_id].project_id
    pool = FakeWorkerPool()
    queue = _make_queue(store, pool)

    queue.start()
    await queue.enqueue(run.id)
    await queue.join()
    await queue.stop()

    # conftest points PAPERSTEIN_WORKSPACE_DIR at tmp_path.
    assert pool.repo_dirs == [tmp_path.resolve() / str(project_id)]


@pytest.mark.anyio
async def test_run_without_experiment_fails_without_invoking_the_worker() -> None:
    store = _Store()
    run = _seed_run(store)
    # Drop the Experiment: no owning Project means no workspace to run in.
    del store.experiments[run.experiment_id]
    pool = FakeWorkerPool()
    queue = _make_queue(store, pool)

    queue.start()
    await queue.enqueue(run.id)
    await queue.join()
    await queue.stop()

    assert run.status == "failed"
    assert run.finished_at is not None
    assert pool.runs == []


@pytest.mark.anyio
async def test_reject_skips_when_experiment_missing() -> None:
    store = _Store()
    run = _seed_run(store)
    del store.experiments[run.experiment_id]
    queue = _make_queue(store, FakeWorkerPool())

    # _reject cannot resolve the owning Project, so it is a no-op.
    await queue._reject(run, _FakeSession(store), reason="late breach")  # type: ignore[bad-argument-type]

    assert store.projects  # untouched


@pytest.mark.anyio
async def test_reject_skips_when_project_missing() -> None:
    store = _Store()
    run = _seed_run(store)
    experiment = store.experiments[run.experiment_id]
    # Drop the Project so _reject resolves the Experiment but not the Project.
    del store.projects[experiment.project_id]
    queue = _make_queue(store, FakeWorkerPool(cap_exceeded=True))

    queue.start()
    await queue.enqueue(run.id)
    await queue.join()
    await queue.stop()

    assert run.status == "failed"


@pytest.mark.anyio
async def test_start_is_idempotent_and_stop_before_start_is_safe() -> None:
    store = _Store()
    run = _seed_run(store)
    pool = FakeWorkerPool()
    queue = _make_queue(store, pool)

    # stop() before any start() is a no-op and must not raise.
    await queue.stop()

    queue.start()
    first = list(queue._consumers)
    queue.start()  # second start must not spawn a second consumer
    assert queue._consumers == first

    await queue.enqueue(run.id)
    await queue.join()
    await queue.stop()
    assert pool.runs == [run]


@pytest.mark.anyio
async def test_no_session_is_open_during_the_worker_call() -> None:
    """The DB session is closed before the long worker call (no idle-in-transaction)."""
    store = _Store()
    run = _seed_run(store)
    open_sessions = 0
    seen_during_worker: list[int] = []

    class _TrackedSession(_FakeSession):
        async def __aenter__(self) -> _TrackedSession:
            nonlocal open_sessions
            open_sessions += 1
            return self

        async def __aexit__(
            self,
            exc_type: type[BaseException] | None,
            exc: BaseException | None,
            tb: TracebackType | None,
        ) -> None:
            nonlocal open_sessions
            open_sessions -= 1

    class _TrackedFactory:
        def __call__(self) -> _TrackedSession:
            return _TrackedSession(store)

    class _Pool:
        async def run_experiment(self, run: ExperimentRun, repo_dir: Path) -> ExperimentOutcome:
            seen_during_worker.append(open_sessions)
            return ExperimentOutcome(metrics={"m": 1.0}, status="succeeded")

    providers.use_worker_pool(_Pool())  # type: ignore[arg-type]
    queue = ExperimentQueue(session_factory=lambda: _TrackedFactory())  # type: ignore[arg-type]
    queue.start()
    await queue.enqueue(run.id)
    await queue.join()
    await queue.stop()

    assert seen_during_worker == [0]
    assert open_sessions == 0
    assert run.status == "succeeded"
    assert run.metrics == {"m": 1.0}


@pytest.mark.anyio
async def test_worker_exception_fails_the_run_in_a_fresh_session() -> None:
    store = _Store()
    run = _seed_run(store)

    class _Boom:
        async def run_experiment(self, run: ExperimentRun, repo_dir: Path) -> ExperimentOutcome:
            raise RuntimeError("cluster lost")

    queue = _make_queue(store, _Boom())
    queue.start()
    await queue.enqueue(run.id)
    await queue.join()
    await queue.stop()

    assert run.status == "failed"
    assert run.finished_at is not None


@pytest.mark.anyio
async def test_run_deleted_while_running_is_logged_not_fatal() -> None:
    store = _Store()
    run = _seed_run(store)

    class _DeletingPool:
        async def run_experiment(self, r: ExperimentRun, repo_dir: Path) -> ExperimentOutcome:
            store.runs.pop(r.id, None)
            return ExperimentOutcome(metrics={}, status="succeeded")

    queue = _make_queue(store, _DeletingPool())
    queue.start()
    await queue.enqueue(run.id)
    await queue.join()
    await queue.stop()
    assert queue._consumers == []  # drained and stopped cleanly after the logged LookupError


@pytest.mark.anyio
async def test_second_rejection_of_a_rejected_project_does_not_transition_again() -> None:
    """A late breach after the Project is already rejected re-reads it and stays guarded."""
    store = _Store()
    run = _seed_run(store)
    project = next(iter(store.projects.values()))
    project.status = "rejected"
    queue = _make_queue(store, FakeWorkerPool())

    await queue._reject(run, _FakeSession(store), reason="second breach")  # type: ignore[bad-argument-type]

    assert project.status == "rejected"
    assert project.rejection_reason == "second breach"
    assert store.reports == {}
