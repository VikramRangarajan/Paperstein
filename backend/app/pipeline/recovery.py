"""Recover work a previous backend process left unfinished.

Pipelines and experiment runs live in this process's memory: the agent is a
child process and the experiment queue is an in-process ``asyncio`` consumer. If
the backend stops while a Project or ExperimentRun is still in flight, nothing
will ever move it to a terminal state, so it would show ``running`` forever.

:func:`recover_interrupted_work` runs once at startup, before the queue starts.
It moves every ``queued``/``running`` ExperimentRun to ``failed``, and every
``running`` Project whose pipeline was actually launched to ``failed`` with an
explanatory ``error_message``. "Launched" means the orchestrator stamped
:data:`PIPELINE_STARTED_KEY` into ``project_metadata`` when it took the Project
to ``running``; rows written directly (the dev seed's example projects) carry no
stamp and are left alone.

This assumes one backend per database: a second backend sharing the database
would fail the first one's in-flight work when it starts.
"""

from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.models import ExperimentRun, Project, utc_now
from app.pipeline.status import advance_status

PIPELINE_STARTED_KEY = "pipeline_started_at"
"""``project_metadata`` key the orchestrator sets when it launches a pipeline."""

INTERRUPTED_MESSAGE = "Interrupted: the backend restarted before this project finished."
"""The ``error_message`` recorded on a Project failed by startup recovery."""

_IN_FLIGHT_RUN_STATUSES: tuple[str, ...] = ("queued", "running")


async def recover_interrupted_work(session: AsyncSession) -> tuple[int, int]:
    """Fail every in-flight ExperimentRun and launched Project; return ``(runs, projects)``.

    Runs are marked ``failed`` with ``finished_at`` stamped. Projects go
    ``running → failed`` through the status gate.
    """
    runs: list[ExperimentRun] = []
    for status in _IN_FLIGHT_RUN_STATUSES:
        result = await session.execute(select(ExperimentRun).where(ExperimentRun.status == status))
        runs.extend(result.scalars().all())
    for run in runs:
        run.status = "failed"
        run.finished_at = utc_now()
        session.add(run)
    await session.commit()

    result = await session.execute(select(Project).where(Project.status == "running"))
    projects = [p for p in result.scalars().all() if PIPELINE_STARTED_KEY in p.project_metadata]
    for project in projects:
        project.error_message = INTERRUPTED_MESSAGE
        await advance_status(project, "failed", session)
    return len(runs), len(projects)


__all__ = ["INTERRUPTED_MESSAGE", "PIPELINE_STARTED_KEY", "recover_interrupted_work"]
