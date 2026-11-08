"""Internal per-project experiment-submission route.

``POST /api/internal/experiments`` is the internal endpoint the coding agent
calls, from inside its per-project container, to enqueue ExperimentRuns for the
Project it is reproducing (Req 17.1). Unlike the user-facing routes it is **not**
authenticated through ``X-Auth-Reference``/:func:`~app.deps.get_current_user`;
it is gated instead by a per-project agent token minted when that Project's
agent container launches (Req 17.2). The agent presents that token in the
``X-Agent-Token`` header, and the request body names the Project and the
Experiment to enqueue.

The per-project token mint happens at container launch in a later task
(the orchestrator's ``mint per-project agent token`` step, Task 20); there is no
dedicated token column on the data model yet. For verification now, the expected
token is held on the Project's free-form ``project_metadata`` JSONB under the
``agent_token`` key, resolved through the small, substitutable
:func:`app.agent_auth.resolve_project_token` seam. That gate — load the Project,
resolve its expected token, constant-time compare the presented one, fail closed
on any gap — is shared with the in-process MCP tools (:mod:`app.mcp_server`)
through :func:`app.agent_auth.authenticate_agent`, so the security logic lives
in one place rather than being duplicated across the two agent-facing surfaces.

Gate behaviour (Req 17.3, 17.4):

- An unknown ``project_id`` yields ``404``.
- A token that does not match the referenced Project yields ``403``.
- An ``experiment_id`` that is not an Experiment declared for that specific
  Project yields ``403``.
- On a match, a ``queued`` ExperimentRun is created and enqueued through the
  :func:`~app.pipeline.enqueue.enqueue_experiment_run` seam and ``202`` is
  returned with the enqueued run's id.
"""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, status
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.agent_auth import AgentAuthError, authenticate_agent
from app.db import get_session
from app.models import Experiment, RunVariant
from app.pipeline.enqueue import enqueue_experiment_run

router = APIRouter(tags=["internal"])


class ExperimentSubmissionRequest(BaseModel):
    """Body of an internal experiment-submission request (Req 17.1, 17.3).

    ``project_id`` names the Project the agent is reproducing and ``experiment_id``
    the paper-declared Experiment whose run to enqueue. ``variant`` selects which
    run of that Experiment to enqueue (``baseline`` = acquired code, ``fixed`` =
    reproduced code) and defaults to ``baseline``; it is validated against the
    :data:`~app.models.RunVariant` value set at the edge.
    """

    project_id: UUID
    experiment_id: UUID
    variant: RunVariant = "baseline"


class ExperimentSubmissionResponse(BaseModel):
    """Payload returned when an ExperimentRun is enqueued (Req 17.3).

    Echoes the Project and Experiment the run was enqueued for, the enqueued
    ``variant``, and the id of the newly created ``queued`` run, so the agent
    can correlate the submission with the run it requested.
    """

    project_id: UUID
    experiment_id: UUID
    variant: RunVariant
    run_id: UUID


@router.post(
    "/internal/experiments",
    status_code=status.HTTP_202_ACCEPTED,
)
async def submit_experiment(
    payload: ExperimentSubmissionRequest,
    agent_token: Annotated[str, Header(alias="X-Agent-Token")],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> ExperimentSubmissionResponse:
    """Enqueue an ExperimentRun for a token-matched Project's declared Experiment.

    The request is gated by the per-project agent token presented in the
    ``X-Agent-Token`` header rather than by a User (Req 17.2). The referenced
    Project is loaded and the presented token validated against it through the
    shared :func:`app.agent_auth.authenticate_agent` gate: an unknown
    ``project_id`` yields ``404`` and a token that does not match the Project
    yields ``403`` (Req 17.4), using a constant-time comparison to avoid a
    timing side-channel. Only an Experiment already declared for **that specific**
    Project may be enqueued, so the ``experiment_id`` is
    looked up scoped to the
    Project's id; an experiment that is not declared for the Project yields
    ``403`` (Req 17.3, 17.4). On a match a ``queued`` ExperimentRun is created
    and handed to the :func:`~app.pipeline.enqueue.enqueue_experiment_run` seam
    and ``202`` is returned with the enqueued run's id.

    Raises:
        HTTPException: ``404`` on an unknown Project, or ``403`` when the token
            does not match the Project or the Experiment is not declared for it.
    """
    try:
        project = await authenticate_agent(payload.project_id, agent_token, session)
    except AgentAuthError as error:
        raise HTTPException(
            status_code=(
                status.HTTP_404_NOT_FOUND if error.not_found else status.HTTP_403_FORBIDDEN
            ),
            detail=error.detail,
        ) from error

    experiment_result = await session.execute(
        select(Experiment).where(
            Experiment.id == payload.experiment_id,
            Experiment.project_id == project.id,
        )
    )
    experiment = experiment_result.scalars().first()
    if experiment is None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Experiment is not declared for this project",
        )

    run = await enqueue_experiment_run(experiment.id, payload.variant, session)
    return ExperimentSubmissionResponse(
        project_id=project.id,
        experiment_id=experiment.id,
        variant=payload.variant,
        run_id=run.id,
    )
