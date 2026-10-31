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

from app.models import Experiment, ExperimentRun, Project
from app.pipeline import providers
from app.pipeline.containers import ExperimentOutcome
from app.pipeline.queue import (
    DEFAULT_EXPERIMENT_MEMORY_MB,
    DEFAULT_EXPERIMENT_WALLCLOCK_SECONDS,
    ExperimentQueue,
)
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

    def _table(self, model: type) -> dict[UUID, object]:
        if model is ExperimentRun:
            return self.runs  # type: ignore[return-value]
        if model is Experiment:
            return self.experiments  # type: ignore[return-value]
        return self.projects  # type: ignore[return-value]


class _FakeSession:
    """A fake async session backed by a shared :class:`_Store`."""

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
        return None

    async def commit(self) -> None:
        return None

    async def refresh(self, obj: object) -> None:
        return None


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


def _seed_run(store: _Store, *, status: str = "fixing") -> ExperimentRun:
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
    assert store.projects[experiment.project_id].status == "fixing"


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
async def test_reject_skips_when_experiment_missing() -> None:
    store = _Store()
    run = _seed_run(store)
    # Drop the Experiment so _reject cannot resolve the owning Project.
    del store.experiments[run.experiment_id]
    queue = _make_queue(store, FakeWorkerPool(cap_exceeded=True))

    queue.start()
    await queue.enqueue(run.id)
    await queue.join()
    await queue.stop()

    # The run status is still persisted; no project exists to reject.
    assert run.status == "failed"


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
    first = queue._consumer
    queue.start()  # second start must not spawn a second consumer
    assert queue._consumer is first

    await queue.enqueue(run.id)
    await queue.join()
    await queue.stop()
    assert pool.runs == [run]
