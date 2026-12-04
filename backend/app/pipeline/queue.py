"""The in-process experiment queue: serial by default, parallel only with SkyPilot.

:class:`ExperimentQueue` is the single, in-process runner for every
:class:`~app.models.ExperimentRun`. It is backed by an :class:`asyncio.Queue` of
run ids fed by ``workers`` consumer tasks, each running one run at a time. With
the default single consumer *at most one* ExperimentRun is in the ``running``
state at any instant on a CPU-only node (Req 13.1, 13.3; Property 8). Up to
``PAPERSTEIN_PARALLEL_RUNS`` runs may execute concurrently, but only with the SkyPilot
worker (each run gets its own cluster); startup refuses a value above 1 for the local
subprocess worker.

Each run is driven through the :class:`~app.pipeline.containers.WorkerPool` seam
obtained from :mod:`app.pipeline.providers` (never constructed directly, Req
8.2). The worker container enforces the real per-experiment wall-clock cap and
memory ceiling and signals a breach via
:attr:`~app.pipeline.containers.ExperimentOutcome.cap_exceeded`; the queue layer
*additionally* bounds the worker call with :func:`asyncio.wait_for` using the
same configurable wall-clock cap, so a hung run can never block the single
consumer forever (Req 13.4). On either kind of breach — ``cap_exceeded`` set or
the wall-clock timeout firing — the owning Project is moved to ``rejected`` with
a descriptive ``rejection_reason`` through :func:`app.pipeline.status.advance_status`
(Req 15.2), a capability gap distinct from ``failed``. The captured metrics,
terminal status, and artifact reference from the
:class:`~app.pipeline.containers.ExperimentOutcome` are persisted onto the
ExperimentRun regardless (Req 13.2).

The queue is **in-process and non-durable** per the spec's explicit non-goal: if
the backend dies mid-run, the queued/running runs are lost. The queue obtains
its own :class:`~sqlalchemy.ext.asyncio.AsyncSession` per run through the
:func:`app.db.get_session_factory` seam (it runs outside any request, so it
cannot use the request-scoped ``get_session`` dependency); tests substitute a
fake session factory there to drive it without Postgres.
"""

import asyncio
import logging
from collections.abc import Callable
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlmodel import select

from app import db
from app.models import Experiment, ExperimentRun, Project, utc_now
from app.pipeline.containers import ExperimentOutcome
from app.pipeline.providers import get_worker_pool
from app.pipeline.report import persist_report
from app.pipeline.status import advance_status, is_legal_transition
from app.pipeline.workspace import workspace_path_for

logger = logging.getLogger(__name__)

DEFAULT_EXPERIMENT_WALLCLOCK_SECONDS: float = 3600.0
"""Default per-experiment wall-clock cap in seconds (1 hour).

Bounds each :class:`~app.models.ExperimentRun`'s execution at the orchestration
level; independent of the end-to-end agent-pipeline budget. Configurable per
:class:`ExperimentQueue` instance (Req 13.4)."""

DEFAULT_EXPERIMENT_MEMORY_MB: int = 4096
"""Default per-experiment memory ceiling in megabytes.

The real :class:`~app.pipeline.containers.WorkerPool` enforces this limit inside
the worker container and signals a breach via ``cap_exceeded``; it is carried
here as the configurable orchestration-level default (Req 13.4)."""


class ExperimentQueue:
    """An in-process queue of :class:`~app.models.ExperimentRun`\\ s: serial by default.

    Backed by an :class:`asyncio.Queue` of run ids and ``workers`` consumer tasks
    (default 1, so at most one run is ``running`` at any instant, Req 13.3). Up to
    ``workers`` (``PAPERSTEIN_PARALLEL_RUNS``) runs execute concurrently, only with
    the SkyPilot worker. :meth:`enqueue` places a
    run id on the queue; the consumer pulls one at a time and drives it through
    the :class:`~app.pipeline.containers.WorkerPool` seam, bounding it by the
    configurable wall-clock cap and routing a cap/timeout breach to the owning
    Project's ``rejected`` transition (Req 13.2, 13.4, 15.2).

    Call :meth:`start` to launch the consumer (wired into the app lifespan) and
    :meth:`stop` to drain in-flight work and shut it down cleanly.
    """

    def __init__(
        self,
        *,
        wallclock_seconds: float = DEFAULT_EXPERIMENT_WALLCLOCK_SECONDS,
        memory_mb: int = DEFAULT_EXPERIMENT_MEMORY_MB,
        session_factory: Callable[[], async_sessionmaker[AsyncSession]] | None = None,
        workers: int = 1,
    ) -> None:
        """Build a queue bound by ``wallclock_seconds`` / ``memory_mb``.

        ``wallclock_seconds`` and ``memory_mb`` are the configurable
        per-experiment caps (defaults 3600s / 4096MB). ``session_factory``
        supplies the async session factory the consumer uses for its own session
        per run; it defaults to :func:`app.db.get_session_factory` so production
        uses the shared engine, and tests pass a fake factory to drive the queue
        without Postgres. ``workers`` is how many runs may execute at once
        (default 1, serial). More than one is only valid with the SkyPilot worker, where each
        run gets its own cluster; ``app.main.parallel_runs`` enforces that at startup.
        """
        if workers < 1:
            raise ValueError("workers must be at least 1")
        self.workers = workers
        self.wallclock_seconds = wallclock_seconds
        self.memory_mb = memory_mb
        self._session_factory = session_factory or db.get_session_factory
        self._queue: asyncio.Queue[UUID] = asyncio.Queue()
        self._consumers: list[asyncio.Task[None]] = []

    def start(self) -> None:
        """Launch the ``workers`` consumer tasks if they are not already running.

        Idempotent: calling it twice does not start more consumers, so the
        concurrency bound holds even if startup wiring runs twice. Each consumer
        runs one experiment at a time, so at most ``workers`` run at once.
        """
        if not self._consumers:
            self._consumers = [asyncio.create_task(self._consume()) for _ in range(self.workers)]

    async def stop(self) -> None:
        """Drain in-flight work and stop the consumer cleanly.

        Waits for every queued run to be processed (:meth:`asyncio.Queue.join`),
        then cancels the idle consumer task and awaits its exit, so no run is
        abandoned mid-flight and no task leaks on shutdown.
        """
        if not self._consumers:
            return
        await self._queue.join()
        for consumer in self._consumers:
            consumer.cancel()
        await asyncio.gather(*self._consumers, return_exceptions=True)
        self._consumers = []

    async def enqueue(self, run_id: UUID) -> None:
        """Place ``run_id`` on the queue for the consumer to run (Req 13.1).

        Returns as soon as the id is queued; the single consumer pulls and runs
        it one at a time. Enqueuing never runs the experiment inline, so the
        caller (the internal route) is not blocked on execution.
        """
        await self._queue.put(run_id)

    async def join(self) -> None:
        """Block until every enqueued run has been fully processed.

        Mirrors :meth:`asyncio.Queue.join`; used by tests to await completion
        deterministically instead of sleeping.
        """
        await self._queue.join()

    async def _consume(self) -> None:
        """Pull and run one id at a time until cancelled (one of ``workers`` consumers).

        Runs forever: each iteration dequeues one run id and executes it (a
        consumer runs one at a time, so ``workers`` bounds the overlap), and marks
        the queue item done even if the run raised, so :meth:`join` can never hang on a failed item.

        A single bad run must never take down its consumer: any
        :class:`Exception` from ``_run_one`` (a worker raising a non-timeout
        error, a DB/commit failure, an illegal-transition bug, ...) is caught,
        logged, and swallowed so the next run still processes. Catching
        :class:`Exception` deliberately excludes :class:`asyncio.CancelledError`
        (a :class:`BaseException` on Python 3.14) so :meth:`stop`'s cancel still
        unwinds the task. The ``finally`` always calls ``task_done`` so
        :meth:`join` (and thus :meth:`stop`) can never hang on an errored item.
        """
        while True:
            run_id = await self._queue.get()
            try:
                await self._run_one(run_id)
            except Exception:
                # Contain the failure to this run; keep the single consumer
                # alive so subsequent runs still process and shutdown cannot
                # hang on an undrained queue. CancelledError is not an
                # Exception, so stop()'s cancel still propagates.
                logger.exception("Experiment run %s failed in the consumer", run_id)
            finally:
                self._queue.task_done()

    async def _run_one(self, run_id: UUID) -> None:
        """Execute a single ExperimentRun end to end, persisting its outcome.

        Opens its own session from the configured factory (the consumer runs
        outside any request), loads the :class:`~app.models.ExperimentRun` and
        marks it ``running``, then closes that session (no transaction stays open
        during the long worker call) and drives it through the
        :class:`~app.pipeline.containers.WorkerPool` under the wall-clock cap. The
        outcome is persisted in a fresh session. On
        a normal return the captured metrics/status/artifact reference are
        persisted; on a cap breach (``cap_exceeded``) or a wall-clock timeout the
        run is recorded ``failed`` and the owning Project is moved to
        ``rejected`` with a ``rejection_reason`` (Req 13.2, 13.4, 15.2). A run id
        that no longer resolves to a row is skipped.
        """
        async with self._session_factory()() as session:
            run = await session.get(ExperimentRun, run_id)
            if run is None:
                return
            run.status = "running"
            session.add(run)
            await session.commit()
            await session.refresh(run)

            # The worker runs in the same per-project workspace the agent works in.
            experiment = await session.get(Experiment, run.experiment_id)
            if experiment is None:
                # No Experiment means no owning Project, hence no workspace to run
                # in. Fail the run rather than leave it ``running``.
                run.status = "failed"
                run.finished_at = utc_now()
                session.add(run)
                await session.commit()
                return
            workspace = workspace_path_for(experiment.project_id)
        # The session is closed here, before the (possibly hours-long) worker call, so no
        # connection sits idle in a transaction while the experiment runs. ``run`` stays
        # usable detached (the session factory sets expire_on_commit=False).

        try:
            outcome = await asyncio.wait_for(
                get_worker_pool().run_experiment(run, workspace),
                timeout=self.wallclock_seconds,
            )
        except TimeoutError:
            # The worker never returned an outcome, so stamp the run's own
            # terminal state here (empty metrics, no artifact) so a
            # timed-out run is not left stuck in ``running`` — consistent
            # with the cap-exceeded path that persists the outcome first.
            async with self._session_factory()() as session:
                run = await self._reload_run(session, run_id)
                run.status = "failed"
                run.finished_at = utc_now()
                session.add(run)
                await session.commit()
                await self._reject(
                    run,
                    session,
                    reason=(
                        "Experiment run exceeded the per-experiment wall-clock cap "
                        f"of {self.wallclock_seconds:g}s"
                    ),
                )
            return
        except Exception:
            # The worker raised (e.g. SkyPilot lost the cluster mid-job). Fail
            # the run so the agent polling it sees a terminal state instead of
            # ``running`` forever, then let the consumer log the error.
            async with self._session_factory()() as session:
                run = await self._reload_run(session, run_id)
                run.status = "failed"
                run.finished_at = utc_now()
                session.add(run)
                await session.commit()
            raise

        async with self._session_factory()() as session:
            run = await self._reload_run(session, run_id)
            await self._persist_outcome(run, outcome, session)
            if outcome.cap_exceeded:
                await self._reject(
                    run,
                    session,
                    reason=(
                        "Experiment run exceeded the per-experiment resource cap "
                        "(wall-clock or memory ceiling)"
                    ),
                )

    @staticmethod
    async def _reload_run(session: AsyncSession, run_id: UUID) -> ExperimentRun:
        """Load ``run_id`` in a fresh session after the worker call.

        The row existed when the run started and nothing deletes runs, so a missing
        row is a bug; it raises (the consumer logs it) rather than hiding it.
        """
        run = await session.get(ExperimentRun, run_id)
        if run is None:
            raise LookupError(f"ExperimentRun {run_id} vanished while it was running")
        return run

    async def _persist_outcome(
        self, run: ExperimentRun, outcome: ExperimentOutcome, session: AsyncSession
    ) -> None:
        """Persist the worker ``outcome`` onto ``run`` (Req 13.2).

        Captures the metrics map, terminal status, and log/artifact reference
        from the :class:`~app.pipeline.containers.ExperimentOutcome` onto the
        ExperimentRun and stamps ``finished_at``, regardless of whether the
        outcome was a success or a cap breach. ``artifact_ref`` is the per-run
        log FILE path the worker wrote (the full log stays on disk for the agent
        to grep later); no DB column holds the full log text.
        """
        run.metrics = outcome.metrics
        run.status = outcome.status
        run.artifact_ref = outcome.artifact_ref
        run.finished_at = utc_now()
        session.add(run)
        await session.commit()

    async def _reject(self, run: ExperimentRun, session: AsyncSession, *, reason: str) -> None:
        """Move the Project owning ``run`` to ``rejected`` with ``reason`` (Req 15.2).

        Resolves the run's Experiment and its owning Project and records the
        ``rejection_reason`` describing the breach. Under the collapsed status
        model (``submitted → running → completed | failed | rejected``) a cap/
        timeout breach happens while the agent-driven Project is ``running``, and
        ``running → rejected`` is a legal transition — so the normal path drives
        the Project to the ``rejected`` terminal and persists its one Report. But
        the transition stays **guarded** by :func:`is_legal_transition` for the
        late-breach case: a run can finish *after* the Project has already reached
        a terminal state (e.g. the agent wrote its report, or an earlier run
        already rejected it), and ``rejected`` is not a legal successor of an
        absorbing terminal. Calling :func:`advance_status` from a terminal state
        would raise ``ValueError`` and kill the consumer, so the guard records the
        breach reason and commits *without* changing the status rather than
        attempting an illegal transition — never an illegal transition and never a
        mutated-but-uncommitted object. A run whose Experiment or Project can no
        longer be resolved is skipped.

        When the legal transition fires, the Project has reached the ``rejected``
        terminal, so the one Report for it is persisted here
        (:func:`app.pipeline.report.persist_report`) recording
        ``rejected_for_resources`` + ``rejection_reason`` (Req 16.1, 16.3). The
        guarded (illegal) branch does not reach a terminal state on this path, so
        it persists no Report.
        """
        experiment = await session.get(Experiment, run.experiment_id)
        if experiment is None:
            return
        # Lock and re-read the Project row (populate_existing refreshes a stale identity-map
        # copy) so two parallel runs rejecting the same Project serialize here: the second
        # sees the first's ``rejected`` status and takes the guarded branch below instead of
        # attempting an illegal ``rejected -> rejected`` transition.
        project = (
            (
                await session.execute(
                    select(Project)
                    .where(Project.id == experiment.project_id)  # type: ignore[arg-type]
                    .with_for_update()
                    .execution_options(populate_existing=True)
                )
            )
            .scalars()
            .first()
        )
        if project is None:
            return
        project.rejection_reason = reason
        if is_legal_transition(project.status, "rejected"):
            # advance_status validates, mutates, and commits the transition.
            await advance_status(project, "rejected", session)
            # The cap breach drove the Project to the ``rejected`` terminal, so
            # persist its one Report recording rejected_for_resources + the
            # rejection_reason (Req 16.1, 16.3). Only on the legal transition:
            # when the guard below skips the transition the Project did not
            # reach a terminal state here, so no Report is persisted on this path.
            await persist_report(project, session)
        else:
            # Transition is illegal from the current status (an already-terminal
            # state from a late-finishing run). Record the breach reason without
            # an illegal transition, committing so the outcome stays consistent.
            session.add(project)
            await session.commit()
