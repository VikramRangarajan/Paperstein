"""Property-based test for Property 8: experiments execute strictly sequentially.

# Feature: backend-systems-design, Property 8: Experiments execute strictly sequentially

Property 8 (design.md, validates Req 4.1, 4.2): "For any set of enqueued
ExperimentRuns, at no instant are two ExperimentRuns in the running status
simultaneously."

This generalizes the fixed-sequence
:func:`tests.test_queue.test_runs_execute_strictly_sequentially` (which enqueues
a hand-picked four runs) with Hypothesis over an *arbitrary* number of enqueued
runs (``0..8``). The REAL code under test is
:class:`app.pipeline.queue.ExperimentQueue` — its single consumer task plus the
:class:`asyncio.Lock` held across each run's whole execution is what guarantees
exactly one run executes at a time (Req 13.1, 13.3). We drive the real queue
through its real ``start()``/``enqueue``/``join()``/``stop()`` surface, substitute
only the session factory seam (the in-memory :class:`tests.test_queue._Store` /
:class:`~tests.test_queue._FakeSession`, no Postgres) and the
:class:`~app.pipeline.containers.WorkerPool` seam (a concurrency-detecting fake).

Concurrency-detection mechanism: the fake :class:`_ConcurrencyGuardPool`'s
``run_experiment`` increments an ``active`` counter on entry and asserts it never
exceeds ``1`` (two runs running at once), **yields control mid-run** one or more
times (``await asyncio.sleep(0)``) so that a buggy queue that failed to serialize
would actually interleave two runs here and trip the assertion, then decrements
on exit. It also tracks the peak observed ``active`` count and records completion
order so the test can assert max concurrency is ``1`` (or ``0`` when nothing was
enqueued) and that the single consumer processes runs FIFO.

Interleaving coverage: Hypothesis generates a *list* of per-run yield counts
(``0..8`` runs, each yielding ``0..3`` times mid-execution). Varying the number
of scheduler yields each run performs changes how the event loop could interleave
runs, so if the single-consumer/lock invariant were broken Hypothesis would have
many distinct interleavings in which to catch an overlap, not just a single fixed
sequence. The list length also varies N (the enqueued-run count), subsuming the
"vary the number of enqueued runs" requirement.

Determinism: Hypothesis generates plain data (the yield-count list), then each
example drives the async queue inside a **fresh event loop** via ``asyncio.run``,
so generation stays outside event-loop concerns and every example is
deterministic. ``deadline=None`` because each example runs a full async queue
drain. The providers seam is reset after every example so a registered worker
pool never leaks between examples.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from uuid import UUID

from hypothesis import given, settings
from hypothesis import strategies as st

from app.models import ExperimentRun
from app.pipeline import providers
from app.pipeline.containers import ExperimentOutcome
from app.pipeline.queue import ExperimentQueue
from tests.test_queue import _factory_seam, _seed_run, _Store


class _ConcurrencyGuardPool:
    """A worker pool that fails if ever entered concurrently (Property 8).

    Models the strictly-sequential invariant directly: ``run_experiment``
    increments ``active`` on entry and asserts it is never greater than ``1`` —
    i.e. two ExperimentRuns are never in the ``running`` status at the same
    instant — then yields control with ``await asyncio.sleep(0)`` so that a queue
    which (incorrectly) ran runs concurrently would overlap *here* and trip the
    assertion, and finally decrements on exit. ``peak`` records the maximum
    observed concurrency and ``order`` records completion order so the test can
    assert FIFO processing by the single consumer.
    """

    def __init__(self, yields_per_run: list[int]) -> None:
        self.active = 0
        self.peak = 0
        self.order: list[UUID] = []
        # Per-enqueue-position number of mid-run scheduler yields; consumed in
        # enqueue order since the single consumer runs runs strictly in order.
        self._yields_per_run = yields_per_run
        self._index = 0

    async def run_experiment(self, run: ExperimentRun, repo_dir: Path) -> ExperimentOutcome:
        self.active += 1
        self.peak = max(self.peak, self.active)
        assert self.active == 1, "two runs were running at once"
        yields = self._yields_per_run[self._index]
        self._index += 1
        # Yield control one or more times so a buggy (concurrent) queue would
        # overlap here and the assertion above would trip on another scheduled
        # run_experiment. Varying the count varies the interleaving opportunities.
        for _ in range(yields):
            await asyncio.sleep(0)
        self.order.append(run.id)
        self.active -= 1
        return ExperimentOutcome(metrics={}, status="succeeded")


@settings(max_examples=100, deadline=None)
@given(yields_per_run=st.lists(st.integers(min_value=0, max_value=3), min_size=0, max_size=8))
def test_property8_runs_execute_strictly_sequentially(yields_per_run: list[int]) -> None:
    """For any set of enqueued runs, never two in ``running`` at once (Property 8).

    For a Hypothesis-generated set of enqueued ExperimentRuns — the list length
    (``0..8``) is the enqueued-run count and each entry is how many times that
    run yields control mid-execution (``0..3``) — drive the REAL
    :class:`~app.pipeline.queue.ExperimentQueue` (single consumer + per-run lock)
    with the concurrency-detecting :class:`_ConcurrencyGuardPool` and assert:

    * the guard was never entered concurrently — peak observed concurrency is
      ``1`` for any non-empty enqueue set, and ``0`` when nothing was enqueued;
    * every enqueued run was processed (``queue.join()`` completes) and reached
      ``succeeded``; and
    * completion order equals enqueue order (the single consumer is FIFO).

    Varying the per-run yield counts varies how the event loop could interleave
    runs, so a broken serialization invariant would have many distinct
    interleavings in which to overlap and trip the guard. Each example runs under
    a fresh event loop via ``asyncio.run`` and the providers seam is reset
    afterwards, so examples are deterministic and never leak a worker pool.
    """
    run_count = len(yields_per_run)

    async def _drive() -> None:
        store = _Store()
        runs = [_seed_run(store) for _ in range(run_count)]

        pool = _ConcurrencyGuardPool(yields_per_run)
        providers.use_worker_pool(pool)  # type: ignore[arg-type]
        queue = ExperimentQueue(session_factory=_factory_seam(store))  # type: ignore[arg-type]

        queue.start()
        for run in runs:
            await queue.enqueue(run.id)
        await queue.join()
        await queue.stop()

        # Peak concurrency is exactly 1 whenever any run executed, 0 otherwise:
        # at no instant were two runs in the ``running`` status simultaneously.
        assert pool.peak == (1 if run_count else 0)
        # Every enqueued run was processed, in enqueue order (FIFO single consumer).
        assert pool.order == [run.id for run in runs]
        assert all(store.runs[run.id].status == "succeeded" for run in runs)

    try:
        asyncio.run(_drive())
    finally:
        providers.reset_providers()
