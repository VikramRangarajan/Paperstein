"""Recover work a previous backend process left unfinished.

Pipelines and experiment runs live in this process's memory: the agent is a
child process and the experiment queue is an in-process ``asyncio`` consumer. If
the backend stops while a Project or ExperimentRun is still in flight, nothing
will ever move it to a terminal state, so it would show ``running`` forever.

:func:`recover_interrupted_work` runs once at startup, before the queue starts,
and moves every non-terminal Project to ``failed`` (with an explanatory
``error_message``) and every ``queued``/``running`` ExperimentRun to ``failed``.
This assumes one backend per database: a second backend sharing the database
would fail the first one's in-flight work when it starts.
"""

from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.models import ExperimentRun, Project, utc_now
from app.pipeline.status import advance_status

INTERRUPTED_MESSAGE = "Interrupted: the backend restarted before this project finished."
"""The ``error_message`` recorded on a Project failed by startup recovery."""

_IN_FLIGHT_RUN_STATUSES: tuple[str, ...] = ("queued", "running")
_IN_FLIGHT_PROJECT_STATUSES: tuple[str, ...] = ("submitted", "running")


async def recover_interrupted_work(session: AsyncSession) -> tuple[int, int]:
    """Fail every in-flight ExperimentRun and Project; return ``(runs, projects)``.

    Runs are marked ``failed`` with ``finished_at`` stamped. Projects go to
    ``failed`` through the status gate; a ``submitted`` Project passes through
    ``running`` first, since ``failed`` is only a legal successor of ``running``.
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

    projects: list[Project] = []
    for status in _IN_FLIGHT_PROJECT_STATUSES:
        result = await session.execute(select(Project).where(Project.status == status))
        projects.extend(result.scalars().all())
    for project in projects:
        project.error_message = INTERRUPTED_MESSAGE
        if project.status == "submitted":
            await advance_status(project, "running", session)
        await advance_status(project, "failed", session)
    return len(runs), len(projects)


__all__ = ["INTERRUPTED_MESSAGE", "recover_interrupted_work"]
