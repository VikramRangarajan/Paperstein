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
"""

import asyncio
from uuid import UUID

from app.pipeline.orchestrator import run_pipeline

# Strong references to in-flight pipeline tasks so the event loop does not
# garbage-collect a scheduled task before it finishes (asyncio only holds a weak
# reference to a bare ``create_task`` result). Each task removes itself on
# completion so the set does not grow without bound.
_tasks: set[asyncio.Task[None]] = set()


def launch_pipeline(project_id: UUID, started_by_user_id: UUID) -> None:
    """Schedule the reproduction pipeline for ``project_id`` as a background task.

    Creates an :mod:`asyncio` task running
    :func:`app.pipeline.orchestrator.run_pipeline` for the Project and returns
    immediately, so the submission request does not wait on the pipeline. The
    task is retained in a module-level set (and discards itself on completion) so
    it cannot be garbage-collected mid-run. ``started_by_user_id`` is the User
    who submitted the Project, carried through to attribute the recorded
    AgentSession (Req 18.1, 18.4). Called only after the Project has been
    committed, so ``project_id`` always refers to a persisted Project.
    """
    task = asyncio.create_task(run_pipeline(project_id, started_by_user_id))
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)
