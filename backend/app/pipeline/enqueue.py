"""The experiment-run enqueue seam.

:func:`enqueue_experiment_run` is the single, substitutable hand-off point the
internal experiment-submission route (Req 17.1, 17.3) calls to place an
:class:`~app.models.ExperimentRun` onto the serialized experiment queue. The
real ``ExperimentQueue`` — the in-process, one-at-a-time runner that dequeues
each run onto a worker container (Task 14) — is built in a later task; until
then this is a no-op stub.

Keeping the hand-off behind one module-level function means the real
``ExperimentQueue`` can replace the body here without touching any route, and
tests can substitute this seam (via ``monkeypatch`` / ``patch``) to assert that
a valid submission enqueues the run exactly once, without starting any
background work. The signature carries the two identifiers the queue needs — the
Experiment the run belongs to and the run's variant — mirroring the
``launch_pipeline`` precedent (Task 8.1).
"""

from uuid import UUID

from app.models import RunVariant


def enqueue_experiment_run(experiment_id: UUID, variant: RunVariant) -> None:
    """Enqueue an ExperimentRun for ``experiment_id`` in the given ``variant``.

    This is the substitutable seam for the experiment queue. The real
    implementation (Task 14) will create the :class:`~app.models.ExperimentRun`
    and hand it to the serialized ``ExperimentQueue`` for one-at-a-time
    execution on a worker container; for now it is an intentional no-op so the
    internal submission route is wired end-to-end without any queue behavior.
    Called only after the referenced Experiment has been confirmed to belong to
    the token-matched Project, so ``experiment_id`` always refers to an
    Experiment declared for that Project (Req 17.3).
    """
    return None
