"""Unit tests for the experiment-run enqueue seam.

The internal-route tests substitute :func:`app.pipeline.enqueue.enqueue_experiment_run`
to assert it is invoked on a valid submission; these tests exercise the real
seam body directly, asserting it creates a ``queued``
:class:`~app.models.ExperimentRun` for the declared Experiment/variant and hands
its id to the registered :class:`~app.pipeline.queue.ExperimentQueue` exactly
once. A fake async session records the persisted row and a fake queue records
the enqueued id, so no Postgres and no background consumer are needed.
"""

from __future__ import annotations

from uuid import UUID, uuid4

import pytest

from app.models import ExperimentRun
from app.pipeline import providers
from app.pipeline.enqueue import enqueue_experiment_run


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


class _RecordingSession:
    """A fake async session that assigns ids and records added rows."""

    def __init__(self) -> None:
        self.added: list[ExperimentRun] = []

    def add(self, obj: ExperimentRun) -> None:
        self.added.append(obj)

    async def commit(self) -> None:
        return None

    async def refresh(self, obj: ExperimentRun) -> None:
        return None


class _RecordingQueue:
    """A fake ExperimentQueue that records enqueued run ids without running them."""

    def __init__(self) -> None:
        self.enqueued: list[UUID] = []

    async def enqueue(self, run_id: UUID) -> None:
        self.enqueued.append(run_id)


@pytest.mark.anyio
async def test_enqueue_creates_queued_run_and_enqueues_its_id() -> None:
    queue = _RecordingQueue()
    restore = providers.use_experiment_queue(queue)  # type: ignore[arg-type]
    session = _RecordingSession()
    experiment_id = uuid4()
    try:
        run = await enqueue_experiment_run(experiment_id, "baseline", session)  # type: ignore[arg-type]
    finally:
        restore()

    # Exactly one queued run was created for the declared experiment/variant.
    assert len(session.added) == 1
    assert run is session.added[0]
    assert run.experiment_id == experiment_id
    assert run.variant == "baseline"
    assert run.status == "queued"
    # Its id was handed to the queue exactly once.
    assert queue.enqueued == [run.id]
