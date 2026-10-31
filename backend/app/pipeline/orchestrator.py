"""The pipeline orchestrator: drives one Project through the lifecycle DAG.

:func:`run_pipeline` is the background ``asyncio`` task set that advances a
single Project from ``submitted`` through ``analyzing → forking → fixing``,
invoking the coding agent once through the :class:`~app.pipeline.agent.AgentRunner`
seam and persisting every record the agent reports (Req 2, 3, 4, 12, 13, 18).
It is the body the :func:`app.pipeline.launch.launch_pipeline` seam schedules
after a Project is submitted; it runs outside any request, so — like the
experiment queue — it opens its own :class:`~sqlalchemy.ext.asyncio.AsyncSession`
through the :func:`app.db.get_session_factory` seam (substituted by a fake in
tests, so the DAG is driven deterministically without Postgres).

Scope of this task (15.1) is the happy-path progression plus the two
credential preconditions; the end-to-end agent-pipeline budget/timeout,
malformed-analysis/fix-failure → ``failed``, agent GPU/too-heavy → ``rejected``
(Task 15.2), and the verify loop (Task 15.3) are layered on later. The DAG here
assumes the agent returns a well-formed SUCCESS :class:`~app.pipeline.agent.AgentResult`:

1. **analyzing** (Req 2.1): ``submitted → analyzing``. ``KIRO_API_KEY`` must be
   present and non-empty — absent/empty moves the Project to ``failed`` *before*
   the agent is invoked (Req 2.6); because ``submitted`` only legally advances to
   ``analyzing`` and ``failed`` is reachable from ``analyzing``, the Project
   enters ``analyzing`` first and then fails without the agent ever running. An
   AgentSession
   is recorded (Req 18.1, 18.4) and a per-project agent token minted so the
   agent's ``submit_experiment`` calls validate (Req 17.2). The agent runs once;
   its :class:`~app.models.Analysis_Result` and one
   :class:`~app.models.Experiment` per declared experiment (carrying
   ``config_found``) are persisted (Req 2.2, 2.3, 12.1, 12.2).
2. **forking** (Req 3.1): ``analyzing → forking``. ``GITHUB_TOKEN`` must be
   present and non-empty — absent/empty fails the Project at acquisition before
   the acquired repo is persisted (Req 3.5). The acquired ``repo_url`` is stored
   on the Project and a :class:`~app.models.Repository_Reference` persisted when
   the agent reported one (Req 3.2, 3.3).
3. **fixing** (Req 4.1): ``forking → fixing``, then the fan-out:
   - **Track A** (Req 13.1): a ``baseline``-variant :class:`~app.models.ExperimentRun`
     is created and enqueued through the experiment-queue seam for each
     ``config_found`` Experiment, reusing
     :func:`app.pipeline.enqueue.enqueue_experiment_run`.
   - **Track B** (Req 4.3, 4.5): each reported :class:`~app.models.Fix_Record`
     is persisted (zero reported fixes persists zero records and continues).

Every status change goes through :func:`app.pipeline.status.advance_status`, the
single legal-transition gate (Property 1).
"""

import os
import secrets
from pathlib import Path
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app import db
from app.models import (
    AgentSession,
    Analysis_Result,
    Experiment,
    Fix_Record,
    Paper,
    Project,
    Repository_Reference,
    utc_now,
)
from app.pipeline.agent import AgentContext, AgentResult
from app.pipeline.enqueue import enqueue_experiment_run
from app.pipeline.providers import get_agent_runner
from app.pipeline.status import advance_status

# The working directory the agent container mounts the acquired repository into.
# The orchestrator only needs a stable path to hand the agent through the
# AgentContext; the real container launch (Task 20) binds it to a host path.
_AGENT_MOUNT = Path("/workspace/repo")


def _mint_agent_token() -> str:
    """Return a fresh, unguessable per-project agent token (Req 17.2).

    The agent presents this token to ``POST /api/internal/experiments`` and the
    internal gate validates it against the value stored on the Project's
    ``project_metadata['agent_token']`` slot. The real container-launch minting
    is Task 20; this is the minimal seam that stores a generated token where the
    internal gate reads it, so the agent's submissions validate now.
    """
    return secrets.token_urlsafe(32)


async def run_pipeline(project_id: UUID, started_by_user_id: UUID) -> None:
    """Drive the Project identified by ``project_id`` through the lifecycle DAG.

    The background ``asyncio`` entry point (scheduled by
    :func:`app.pipeline.launch.launch_pipeline`). Opens its own session from the
    :func:`app.db.get_session_factory` seam and advances the Project
    ``submitted → analyzing → forking → fixing`` for the happy path, failing
    before the agent runs when ``KIRO_API_KEY`` is absent/empty (Req 2.6) and at
    acquisition when ``GITHUB_TOKEN`` is absent/empty (Req 3.5). ``started_by_user_id``
    is the User who submitted the Project; it attributes the recorded
    :class:`~app.models.AgentSession` (Req 18.1, 18.4). A ``project_id`` that no
    longer resolves to a row is a no-op.
    """
    async with db.get_session_factory()() as session:
        project = await session.get(Project, project_id)
        if project is None:
            return
        await _drive(project, started_by_user_id, session)


async def _drive(project: Project, started_by_user_id: UUID, session: AsyncSession) -> None:
    """Advance ``project`` through analyzing → forking → fixing on the happy path.

    Enforces the two credential preconditions, invokes the agent once, and
    persists every reported record. Each stage is a small helper so Task 15.2/15.3
    can extend the DAG (timeouts, rejection, the verify loop) without rewriting
    the happy path.
    """
    # --- analyzing (Req 2.1, 2.6) --------------------------------------------
    # ``submitted`` only legally advances to ``analyzing``; ``failed`` is reached
    # from ``analyzing`` (see LEGAL_TRANSITIONS). So enter ``analyzing`` first,
    # then fail *before invoking the agent* when the credential is absent/empty.
    await advance_status(project, "analyzing", session)
    if not os.environ.get("KIRO_API_KEY"):
        await _fail(
            project,
            session,
            error_message="KIRO_API_KEY is absent or empty; cannot invoke the coding agent.",
        )
        return

    token = _mint_agent_token()
    project.project_metadata = {**project.project_metadata, "agent_token": token}
    session.add(project)
    await session.commit()

    await _record_agent_session(project, started_by_user_id, session)

    paper = await session.get(Paper, project.paper_id)
    source_ref = paper.source_ref if paper is not None else ""
    result = await get_agent_runner().run(
        AgentContext(
            project_id=project.id,
            paper_source_ref=source_ref,
            agent_token=token,
            mount_path=str(_AGENT_MOUNT),
        )
    )

    await _persist_analysis(project, result, session)

    # --- forking (Req 3.1, 3.3, 3.5) -----------------------------------------
    if not os.environ.get("GITHUB_TOKEN"):
        await _fail(
            project,
            session,
            error_message="GITHUB_TOKEN is absent or empty; cannot acquire the repository.",
        )
        return
    await advance_status(project, "forking", session)
    await _persist_repository(project, result, session)

    # --- fixing: fan-out Track A + Track B (Req 4.1, 4.3, 4.5, 13.1) ---------
    await advance_status(project, "fixing", session)
    await _enqueue_baseline_runs(project, result, session)
    await _persist_fix_records(project, result, session)


async def _fail(project: Project, session: AsyncSession, *, error_message: str) -> None:
    """Move ``project`` to ``failed`` with ``error_message`` through the gate.

    Persists a descriptive ``error_message`` and routes the terminal transition
    through :func:`advance_status`; ``failed`` is a legal successor of every
    working stage, so this is valid from both ``submitted`` (the KIRO_API_KEY
    precondition) and ``forking`` (the GITHUB_TOKEN precondition).
    """
    project.error_message = error_message
    await advance_status(project, "failed", session)


async def _record_agent_session(
    project: Project, started_by_user_id: UUID, session: AsyncSession
) -> None:
    """Persist the :class:`~app.models.AgentSession` for this run (Req 18.1, 18.4).

    Scopes the session to the Project and its owning Team, attributes it to the
    submitting User (``started_by_user_id``), and stamps the UTC start time.
    """
    agent_session = AgentSession(
        project_id=project.id,
        team_id=project.team_id,
        started_by_user_id=started_by_user_id,
        started_at=utc_now(),
        agent_metadata={"mount_path": str(_AGENT_MOUNT)},
    )
    session.add(agent_session)
    await session.commit()


async def _persist_analysis(project: Project, result: AgentResult, session: AsyncSession) -> None:
    """Persist the Analysis_Result and one Experiment per declared experiment.

    Writes exactly one :class:`~app.models.Analysis_Result` from the agent's
    reported analysis (Req 2.3) and one :class:`~app.models.Experiment` per
    :class:`~app.pipeline.agent.ExperimentSpec`, carrying its ``config_found``
    flag (Req 12.1, 12.2). Called on the success path, where ``result.analysis``
    is guaranteed present by the AgentResult invariant.
    """
    assert result.analysis is not None  # noqa: S101 - guaranteed by the success-path invariant
    session.add(Analysis_Result(project_id=project.id, content=result.analysis.content))
    for spec in result.experiments:
        session.add(
            Experiment(
                project_id=project.id,
                name=spec.name,
                number=spec.number,
                hyperparameters=spec.hyperparameters,
                config_found=spec.config_found,
            )
        )
    await session.commit()


async def _persist_repository(project: Project, result: AgentResult, session: AsyncSession) -> None:
    """Persist the acquired repo URL on the Project and its Repository_Reference.

    Stores the agent's acquired ``repo_url`` on the Project (Req 3.2) and, when
    the agent reported acting on a source repository, persists a
    :class:`~app.models.Repository_Reference` and links it to the Project's Paper
    (Req 3.3). A run with no source repo (the agent scaffolded a new one) leaves
    the Paper's reference unset.
    """
    project.repo_url = result.repo_url
    session.add(project)
    if result.repository_reference is not None:
        ref = result.repository_reference
        repository = Repository_Reference(host_url=ref.host_url, owner=ref.owner, name=ref.name)
        session.add(repository)
        await session.commit()
        await session.refresh(repository)
        paper = await session.get(Paper, project.paper_id)
        if paper is not None:
            paper.repository_reference_id = repository.id
            session.add(paper)
    await session.commit()


async def _enqueue_baseline_runs(
    project: Project, result: AgentResult, session: AsyncSession
) -> None:
    """Fan out Track A: enqueue a baseline run for each ``config_found`` experiment.

    For every Experiment the agent reported with ``config_found`` set, creates
    and enqueues a ``baseline``-variant :class:`~app.models.ExperimentRun`
    through :func:`app.pipeline.enqueue.enqueue_experiment_run`, so the single
    serialized queue consumer runs each baseline one at a time (Req 13.1).
    Experiments without a located config are skipped: no baseline run is
    enqueued for them.
    """
    config_found_names = {spec.name for spec in result.experiments if spec.config_found}
    if not config_found_names:
        return
    experiments = await _load_project_experiments(project.id, session)
    for experiment in experiments:
        if experiment.name in config_found_names:
            await enqueue_experiment_run(experiment.id, "baseline", session)


async def _load_project_experiments(project_id: UUID, session: AsyncSession) -> list[Experiment]:
    """Return the Experiments persisted for ``project_id``.

    Uses the ORM ``select`` surface so the baseline fan-out enqueues runs for the
    Experiment rows just persisted (which now carry their database ids), rather
    than re-deriving them from the agent result.
    """
    result = await session.execute(select(Experiment).where(Experiment.project_id == project_id))
    return list(result.scalars().all())


async def _persist_fix_records(
    project: Project, result: AgentResult, session: AsyncSession
) -> None:
    """Persist Track B: one Fix_Record per fix the agent reported (Req 4.3, 4.5).

    Writes one :class:`~app.models.Fix_Record` per reported
    :class:`~app.pipeline.agent.FixRecordInput`. When the agent reported no
    fixes, zero records are persisted and the DAG continues unchanged (Req 4.5).
    """
    for fix in result.fix_records:
        session.add(Fix_Record(project_id=project.id, category=fix.category, summary=fix.summary))
    await session.commit()
