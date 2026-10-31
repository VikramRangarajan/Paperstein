"""The pipeline-launch seam.

:func:`launch_pipeline` is the single, substitutable hand-off point a route
calls after a Project has been persisted, to kick off the reproduction pipeline
for it (Req 1, 11.1). It schedules the :func:`app.pipeline.orchestrator.run_pipeline`
``asyncio`` task set — the DAG driver that advances the Project through its
lifecycle — as a background task, so the submission request returns immediately
and is never blocked on pipeline completion.

Keeping the hand-off behind one module-level function means a route never
touches the orchestrator directly, and tests can substitute this seam (via
``monkeypatch`` / ``patch``) to assert that a successful submission launches the
pipeline exactly once, without starting any background work.

An unexpected exception raised by the background pipeline task (anything not
already handled by the orchestrator's own failure paths) is retrieved and logged
by the task's done-callback, so it surfaces in the logs instead of being lost as
a garbage-collection-time "Task exception was never retrieved" warning.
"""

import asyncio
import functools
import logging
from uuid import UUID

from app.pipeline.orchestrator import run_pipeline

logger = logging.getLogger(__name__)

# Strong references to in-flight pipeline tasks so the event loop does not
# garbage-collect a scheduled task before it finishes (asyncio only holds a weak
# reference to a bare ``create_task`` result). Each task removes itself on
# completion so the set does not grow without bound.
_tasks: set[asyncio.Task[None]] = set()


def _on_task_done(project_id: UUID, task: asyncio.Task[None]) -> None:
    """Done-callback for a background pipeline task.

    Removes ``task`` from :data:`_tasks` (so the set does not grow without
    bound) and retrieves its outcome so an unexpected exception is logged rather
    than lost as a garbage-collection-time "Task exception was never retrieved"
    warning. A cancelled task is ignored (calling ``result()``/``exception()``
    on it would raise ``CancelledError``). ``project_id`` is bound when the
    callback is built so the log line identifies the affected Project.
    """
    _tasks.discard(task)
    if task.cancelled():
        return
    exc = task.exception()
    if exc is not None:
        logger.error("Pipeline task for project %s failed", project_id, exc_info=exc)


def launch_pipeline(project_id: UUID, started_by_user_id: UUID) -> None:
    """Schedule the reproduction pipeline for ``project_id`` as a background task.

    Creates an :mod:`asyncio` task running
    :func:`app.pipeline.orchestrator.run_pipeline` for the Project and returns
    immediately, so the submission request does not wait on the pipeline. The
    task is retained in a module-level set until it completes (its done-callback
    discards it and logs any unexpected exception) so it cannot be
    garbage-collected mid-run. ``started_by_user_id`` is the User
    who submitted the Project, carried through to attribute the recorded
    AgentSession (Req 18.1, 18.4). Called only after the Project has been
    committed, so ``project_id`` always refers to a persisted Project.
    """
    task = asyncio.create_task(run_pipeline(project_id, started_by_user_id))
    _tasks.add(task)
    task.add_done_callback(functools.partial(_on_task_done, project_id))
