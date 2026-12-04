"""The pipeline orchestrator: a thin launcher for the agent-driven pipeline.

:func:`run_pipeline` is the background ``asyncio`` entry point that launches the
long-running coding agent for one Project and then gets out of the way. The agent
drives *everything* — analyze the paper, find/fork/create the repository,
implement and clean the code, declare and submit experiments, read their logs to
debug and iterate, decide reproduced-or-not under the fixed compute envelope, and
write the report — reaching back into Paperstein only through the token-gated
in-process MCP tools (:mod:`app.mcp_server`). The orchestrator therefore no
longer analyzes, forks, fixes, runs a verification gate, or persists
analysis/experiments/fixes/report: those are the agent's job now.

What the launcher does, in order (and nothing more):

1. Resolve the Project from ``project_id`` (a stale id is a no-op).
2. Advance the Project ``submitted → running`` — the single active state and the
   only legal successor of ``submitted``.
3. Enforce the two credential preconditions. ``KIRO_API_KEY`` (the headless CLI
   auth) and ``GITHUB_TOKEN`` (the agent's ``gh``/``git`` tooling) must both be
   present and non-empty; a missing one takes the legal ``running → failed`` edge
   with a descriptive ``error_message`` (Req 2.6, 3.5) before any token is minted
   or agent launched.
4. Mint the per-project agent token into ``project_metadata['agent_token']`` — the
   exact slot :mod:`app.agent_auth` / :mod:`app.routes.internal` /
   :mod:`app.mcp_server` read — so the agent's tool calls authenticate (Req 17.2).
5. Record the :class:`~app.models.AgentSession`, attributed to the submitting
   User (Req 18.1, 18.4).
6. Invoke the :class:`~app.pipeline.agent.AgentRunner` seam exactly once under the
   end-to-end wall-clock budget (:func:`asyncio.wait_for`). A timeout moves the
   Project to ``failed`` and cancels the agent (Req 2.4).
   Before this, the per-project workspace (:mod:`app.pipeline.workspace`) is
   created and the agent definition provisioned into it; a missing definition
   fails the Project. Any runner exception (not just a timeout) also fails it,
   with secret values redacted from the message.
7. Defensively terminalize. The agent is expected to drive the Project to a
   terminal state itself (by calling ``write_report`` over MCP). If
   :meth:`~app.pipeline.agent.AgentRunner.run` returns (or raises) without the
   Project having reached a terminal state, the launcher moves it to ``failed``
   with an explanatory message, so a Project is never left stuck in ``running``.

Every status change goes through :func:`app.pipeline.status.advance_status`, the
single legal-transition gate (Property 1). The end-to-end agent budget
(:data:`DEFAULT_AGENT_PIPELINE_BUDGET_SECONDS`) is independent of the
per-experiment wall-clock cap in :mod:`app.pipeline.queue` — two separately
configurable caps that deliberately do not share a constant (Req 13.4, 15.4).
"""

import asyncio
import os
import secrets
from pathlib import Path
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app import db
from app.models import AgentSession, Paper, Project, Repository_Reference, utc_now
from app.pipeline.agent import AgentContext
from app.pipeline.agent_runner import mcp_endpoint
from app.pipeline.providers import get_agent_runner
from app.pipeline.recovery import PIPELINE_STARTED_KEY
from app.pipeline.status import advance_status, is_terminal
from app.pipeline.workspace import AgentDefinitionError, provision_workspace

_SECRET_ENV_VARS = ("KIRO_API_KEY", "GITHUB_TOKEN")
"""Env vars whose values must never appear in a persisted error message."""

DEFAULT_AGENT_PIPELINE_BUDGET_SECONDS: float = 3600.0
"""Default end-to-end agent-pipeline wall-clock budget in seconds (1 hour).

Bounds the *whole* agent run — the agent does everything in one
:meth:`~app.pipeline.agent.AgentRunner.run` call — as a single
:func:`asyncio.wait_for`; exceeding it moves the Project to ``failed`` with a
timeout ``error_message`` and cancels the agent (Req 2.4). It is **independent**
of :data:`app.pipeline.queue.DEFAULT_EXPERIMENT_WALLCLOCK_SECONDS`, the
per-experiment cap: the two budgets happen to share the 1-hour default but are
separate, separately configurable concepts and deliberately do not reuse the
same constant (Req 13.4, 15.4)."""

AGENT_BUDGET_ENV = "PAPERSTEIN_AGENT_BUDGET_SECONDS"
"""Env var overriding the end-to-end agent budget (positive seconds)."""


def agent_budget_from_env() -> float:
    """Return ``PAPERSTEIN_AGENT_BUDGET_SECONDS`` when it is a positive number, else the default.

    A paper with several experiments on a remote cluster can need more than an
    hour, since every run pays the cluster's provisioning time.
    """
    try:
        value = float(os.environ.get(AGENT_BUDGET_ENV, ""))
    except ValueError:
        return DEFAULT_AGENT_PIPELINE_BUDGET_SECONDS
    return value if value > 0 else DEFAULT_AGENT_PIPELINE_BUDGET_SECONDS


def _mint_agent_token() -> str:
    """Return a fresh, unguessable per-project agent token (Req 17.2).

    The agent presents this token to the MCP tools and to
    ``POST /api/internal/experiments``; both gates validate it against the value
    stored on the Project's ``project_metadata['agent_token']`` slot through the
    shared :mod:`app.agent_auth` seam.
    """
    return secrets.token_urlsafe(32)


async def run_pipeline(
    project_id: UUID,
    started_by_user_id: UUID,
    *,
    agent_budget_seconds: float | None = None,
) -> None:
    """Launch the agent for ``project_id`` and defensively terminalize on exit.

    The background ``asyncio`` entry point (scheduled by
    :func:`app.pipeline.launch.launch_pipeline`). Opens its own session from the
    :func:`app.db.get_session_factory` seam and launches the long-running coding
    agent, which drives the whole reproduction task and reports back through MCP.
    ``started_by_user_id`` is the User who submitted the Project; it attributes
    the recorded :class:`~app.models.AgentSession` (Req 18.1, 18.4).
    ``agent_budget_seconds`` is the configurable end-to-end wall-clock budget
    bounding the single agent call (default :func:`agent_budget_from_env`,
    independent of the
    per-experiment cap). A ``project_id`` that no longer resolves to a row is a
    no-op.
    """
    async with db.get_session_factory()() as session:
        project = await session.get(Project, project_id)
        if project is None:
            return
        budget = agent_budget_from_env() if agent_budget_seconds is None else agent_budget_seconds
        await _launch(project, started_by_user_id, session, budget)


async def _launch(
    project: Project,
    started_by_user_id: UUID,
    session: AsyncSession,
    agent_budget_seconds: float,
) -> None:
    """Enforce preconditions, move to ``running``, invoke the agent, terminalize.

    The whole launcher body (see the module docstring). The Project first enters
    ``running`` — the single active state and the only legal successor of
    ``submitted`` — and the credential preconditions are then checked, failing
    the Project ``running → failed`` (legal) before any token is minted or agent
    launched when a credential is missing. The single agent call is bounded by
    ``agent_budget_seconds``; and whatever the agent does, the Project is
    guaranteed to end in a terminal state — the agent's own ``write_report``
    verdict when it reports one, else the launcher's defensive ``failed``.
    """
    # --- running: the single active state (the only legal successor of
    # ``submitted``). The Project enters it before the credential checks because
    # ``submitted`` legally advances only to ``running``; a precondition failure
    # then takes the legal ``running → failed`` edge without minting a token or
    # launching the agent.
    project.project_metadata = {
        **project.project_metadata,
        PIPELINE_STARTED_KEY: utc_now().isoformat(),
    }
    await advance_status(project, "running", session)

    # --- credential preconditions (Req 2.6, 3.5) -----------------------------
    if not os.environ.get("KIRO_API_KEY"):
        await _fail(
            project,
            session,
            error_message="KIRO_API_KEY is absent or empty; cannot invoke the coding agent.",
        )
        return
    if not os.environ.get("GITHUB_TOKEN"):
        await _fail(
            project,
            session,
            error_message="GITHUB_TOKEN is absent or empty; cannot invoke the coding agent.",
        )
        return

    # --- per-project workspace + agent definition ----------------------------
    # The agent's cwd. Kiro discovers workspace agents in <cwd>/.kiro/agents, so
    # the definition is copied in; a missing/uncopyable one fails the Project.
    try:
        workspace = provision_workspace(project.id, mcp_endpoint())
    except AgentDefinitionError as exc:
        await _fail(project, session, error_message=_redact(str(exc)))
        return

    # --- mint the per-project agent token (Req 17.2) -------------------------
    token = _mint_agent_token()
    project.project_metadata = {**project.project_metadata, "agent_token": token}
    session.add(project)
    await session.commit()

    # --- record the AgentSession (Req 18.1, 18.4) ----------------------------
    await _record_agent_session(project, started_by_user_id, session, workspace)

    paper = await session.get(Paper, project.paper_id)
    source_ref = paper.source_ref if paper is not None else ""
    repository = (
        await session.get(Repository_Reference, paper.repository_reference_id)
        if paper is not None and paper.repository_reference_id is not None
        else None
    )
    ctx = AgentContext(
        project_id=project.id,
        paper_source_ref=source_ref,
        agent_token=token,
        mount_path=str(workspace),
        repository_url=repository.host_url if repository is not None else None,
    )

    # --- invoke the agent once under the end-to-end budget (Req 2.4) ---------
    # The agent drives the whole run and reports its verdict through MCP, which
    # moves the Project to a terminal state. On timeout, wait_for cancels the
    # agent and the Project fails with a timeout message.
    try:
        await asyncio.wait_for(get_agent_runner().run(ctx), timeout=agent_budget_seconds)
    except TimeoutError:
        await _fail(
            project,
            session,
            error_message=(
                "The agent pipeline exceeded its end-to-end wall-clock budget of "
                f"{agent_budget_seconds:g}s; the agent run was cancelled."
            ),
        )
        return
    except Exception as exc:
        # Any other runner failure (kiro-cli missing, spawn error, ...). Not
        # BaseException: CancelledError must still propagate. The agent may have
        # reported a verdict before crashing, so only fail a non-terminal Project.
        await session.refresh(project)
        if not is_terminal(project.status):
            await _fail(
                project,
                session,
                error_message=_redact(f"The agent run crashed: {type(exc).__name__}: {exc}"),
            )
        return

    # --- defensive terminalization -------------------------------------------
    # The agent should have driven the Project to a terminal state via
    # write_report. Re-read it from the DB (the MCP tool committed from its own
    # session, so this orchestrator session's identity-mapped copy is stale under
    # expire_on_commit=False) and, only if it is still non-terminal, fail it so a
    # Project is never left stuck in ``running``.
    await session.refresh(project)
    if not is_terminal(project.status):
        await _fail(
            project,
            session,
            error_message=(
                "The agent run ended without writing a report; the project did not "
                "reach a terminal state."
            ),
        )


def _redact(message: str) -> str:
    """Replace any secret env-var value appearing in ``message`` with ``[redacted]``."""
    for name in _SECRET_ENV_VARS:
        value = os.environ.get(name)
        if value:
            message = message.replace(value, "[redacted]")
    return message


async def _fail(project: Project, session: AsyncSession, *, error_message: str) -> None:
    """Move ``project`` to ``failed`` with ``error_message`` through the gate.

    Persists a descriptive ``error_message`` and routes the terminal transition
    through :func:`advance_status`. ``failed`` is a legal successor of
    ``running`` — the only non-terminal state it is ever called from (the
    credential-precondition failures, the budget timeout, and the defensive
    post-run terminalization all occur after the Project has entered
    ``running``). It only sets the terminal status and message; it never persists
    a Report — in the agent-driven model the Report is the agent's job via
    ``write_report``, and a Project that fails without the agent reporting one
    simply has no Report (the public retrieval surface already tolerates a null
    report).
    """
    project.error_message = error_message
    await advance_status(project, "failed", session)


async def _record_agent_session(
    project: Project, started_by_user_id: UUID, session: AsyncSession, workspace: Path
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
        agent_metadata={"mount_path": str(workspace)},
    )
    session.add(agent_session)
    await session.commit()
