"""The experiment-run enqueue seam.

:func:`enqueue_experiment_run` is the single, substitutable hand-off point the
internal experiment-submission route (Req 17.1, 17.3) calls to place an
:class:`~app.models.ExperimentRun` onto the serialized experiment queue. It
creates the ``queued`` :class:`~app.models.ExperimentRun` row for the declared
Experiment/variant, persists it, and hands its id to the in-process
:class:`~app.pipeline.queue.ExperimentQueue` (obtained through the provider seam
in :mod:`app.pipeline.providers`) for one-at-a-time execution on a worker
container (Task 14).

Keeping the hand-off behind one module-level function means the route never
touches the queue directly, and tests can substitute this seam (via
``monkeypatch`` / ``patch``) to assert that a valid submission enqueues the run
exactly once, without starting any background work. The signature carries the
two identifiers the queue needs — the Experiment the run belongs to and the
run's variant — plus the request's session so the run row is created in the same
transaction that validated the submission.
"""

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.models import ExperimentRun, RunSpec, RunVariant
from app.pipeline.providers import get_experiment_queue


async def enqueue_experiment_run(
    experiment_id: UUID,
    variant: RunVariant,
    session: AsyncSession,
    *,
    run_spec: RunSpec | None = None,
) -> ExperimentRun:
    """Create a ``queued`` ExperimentRun and enqueue it for serialized execution.

    Persists a new :class:`~app.models.ExperimentRun` (status ``queued``) for
    ``experiment_id`` in the given ``variant`` using the request ``session``,
    then hands its id to the registered
    :class:`~app.pipeline.queue.ExperimentQueue` so the single consumer runs it
    one at a time on a worker container (Req 13.1). Called only after the
    referenced Experiment has been confirmed to belong to the token-matched
    Project, so ``experiment_id`` always refers to an Experiment declared for
    that Project (Req 17.3). Returns the created run.

    When ``run_spec`` is given it is serialized (``model_dump``) onto the run's
    nullable ``run_spec`` JSONB column so the worker runs the agent-owned
    ``setup``/``run`` shell contract; the default ``None`` leaves the run on the
    default experiment contract (``python experiment.py ...`` writing
    ``metrics.json``).
    """
    run = ExperimentRun(
        experiment_id=experiment_id,
        variant=variant,
        status="queued",
        run_spec=run_spec.model_dump() if run_spec is not None else None,
    )
    session.add(run)
    await session.commit()
    await session.refresh(run)
    await get_experiment_queue().enqueue(run.id)
    return run
