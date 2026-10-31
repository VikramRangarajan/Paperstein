"""The pipeline-launch seam.

:func:`launch_pipeline` is the single, substitutable hand-off point a route
calls after a Project has been persisted, to kick off the reproduction pipeline
for it (Req 1, 11.1). The real orchestrator — the ``asyncio`` task set that
drives a Project through its lifecycle DAG — is built in a later task
(Task 15); until then this is a no-op stub.

Keeping the hand-off behind one module-level function means the real
orchestrator can replace the body here without touching any route, and tests can
substitute this seam (via ``monkeypatch`` / ``patch``) to assert that a
successful submission launches the pipeline exactly once, without starting any
background work.
"""

from uuid import UUID


def launch_pipeline(project_id: UUID) -> None:
    """Launch the reproduction pipeline for the Project identified by ``project_id``.

    This is the substitutable seam for the Project pipeline. The real
    implementation (Task 15) will schedule the orchestrator's ``asyncio`` task
    set for the Project; for now it is an intentional no-op so submission is
    wired end-to-end without any pipeline behavior. Called only after the
    Project has been committed, so ``project_id`` always refers to a persisted
    Project.
    """
    return None
