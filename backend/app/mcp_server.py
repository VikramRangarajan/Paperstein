"""The in-process MCP server exposing the agent-facing pipeline tools.

Paperstein's coding agent drives a Project forward through a small set of tools
served over the Model Context Protocol (MCP). The server is built with FastMCP
and mounted on the FastAPI app as an in-process ASGI sub-app (see
:func:`app.main.create_app`): FastMCP's streamable-HTTP transport is obtained
via ``mcp.http_app(path="/")`` and mounted at ``/mcp``, and that transport runs
a session manager in its *own* lifespan, so the FastAPI app composes the MCP
app's lifespan alongside its own startup (see :func:`app.main.lifespan`).

Every tool is gated by the per-project agent token through the shared
:func:`app.agent_auth.authenticate_agent` helper — the *same* gate the internal
route uses — and is scoped to **only** that token's Project: an unknown Project
or a token mismatch raises a :class:`~fastmcp.exceptions.ToolError` (analogous to
the route's ``404``/``403``), and every experiment/run lookup is filtered by the
authorized Project's id so a tool can never touch another Project's rows. No API
keys (``KIRO_API_KEY`` / ``GITHUB_TOKEN``) are accepted in any tool argument or
returned in any result; the tools concern only the per-project agent token and
the Project's own domain rows.

The tools run outside any HTTP request (the MCP transport invokes them directly),
so each opens its own :class:`~sqlalchemy.ext.asyncio.AsyncSession` through the
:func:`app.db.get_session_factory` seam — exactly like the orchestrator and the
experiment queue — rather than the request-scoped ``get_session`` dependency.
Each tool persists immediately and independently, so a Project fills in
progressively as the agent calls them. The agent is the pipeline: the status
model collapses to ``submitted → running → completed | failed | rejected`` and
the Project is already ``running`` when the agent calls the tools, so
:func:`write_report` advances ``running → completed | failed | rejected`` (all
legal) through :func:`app.pipeline.status.advance_status`, reusing
:func:`app.pipeline.report.persist_report`, and raises a clear error rather than
forcing an illegal transition. :func:`set_activity` lets the agent post a short
free-text progress line onto the Project for the live UI.
"""

from pathlib import Path
from typing import Any
from uuid import UUID

from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from sqlmodel import select

from app import db
from app.agent_auth import AgentAuthError, authenticate_agent
from app.models import (
    Analysis_Result,
    Experiment,
    ExperimentRun,
    Fix_Record,
    FixCategory,
    Paper,
    RunSpec,
    RunVariant,
)
from app.pipeline.enqueue import enqueue_experiment_run
from app.pipeline.report import ReportVerdict, persist_report
from app.pipeline.status import advance_status, is_legal_transition

mcp: FastMCP = FastMCP("Paperstein")
"""The in-process MCP server mounted on the FastAPI app at ``/mcp``.

Built once at import time so ``mcp.http_app(...)`` can be mounted by
:func:`app.main.create_app` and its lifespan composed by
:func:`app.main.lifespan`. The six agent-facing tools are registered on it
below via the ``@mcp.tool`` decorator.
"""

_MAX_FIX_SUMMARY_LENGTH = 500
"""Fix summary length ceiling, mirroring :attr:`app.models.Fix_Record.summary`'s
``max_length``. Validated at the tool edge so an over-long summary is a clean
tool error, never a truncated/rejected DB write."""


async def _authenticate(project_id: UUID, agent_token: str, session: Any) -> Any:
    """Authorize ``agent_token`` for ``project_id`` or raise a :class:`ToolError`.

    Thin adapter over the shared :func:`app.agent_auth.authenticate_agent` gate
    that maps its transport-neutral :class:`~app.agent_auth.AgentAuthError` onto
    the MCP :class:`~fastmcp.exceptions.ToolError` every tool surfaces (the MCP
    analogue of the internal route's ``404``/``403``). The error detail is reused
    verbatim so the agent sees the same message either surface would give.
    """
    try:
        return await authenticate_agent(project_id, agent_token, session)
    except AgentAuthError as error:
        raise ToolError(error.detail) from error


@mcp.tool
async def declare_experiment(
    agent_token: str,
    project_id: UUID,
    name: str,
    number: int,
    hyperparameters: dict[str, Any],
    config_found: bool = True,
    paper_metrics: dict[str, float] | None = None,
) -> UUID:
    """Persist one paper-declared :class:`~app.models.Experiment` for the Project.

    Gated by ``agent_token`` for ``project_id`` and scoped to that Project. The
    agent supplies the Experiment's human ``name``, the paper's ``number`` for
    it, and its ``hyperparameters``; ``config_found`` records whether a matching
    repo config was located and defaults to ``True`` since the agent is
    declaring a runnable experiment (mirroring the fields
    :func:`app.pipeline.orchestrator._persist_analysis` sets). ``paper_metrics``
    is the optional map of numbers the paper itself reports for this experiment,
    using exactly the metric names and scale the run's metrics file will write
    (``None`` is stored as ``{}``). Returns the new
    Experiment's id so the agent can submit runs against it.

    Raises:
        ToolError: when the Project is unknown or the token does not match it.
    """
    async with db.get_session_factory()() as session:
        project = await _authenticate(project_id, agent_token, session)
        experiment = Experiment(
            project_id=project.id,
            name=name,
            number=number,
            hyperparameters=hyperparameters,
            config_found=config_found,
            paper_metrics=paper_metrics or {},
        )
        session.add(experiment)
        await session.commit()
        await session.refresh(experiment)
        return experiment.id


@mcp.tool
async def submit_experiment(
    agent_token: str,
    project_id: UUID,
    experiment_id: UUID,
    variant: RunVariant,
    setup: list[str],
    run: list[str],
    metrics_path: str,
) -> UUID:
    """Enqueue an :class:`~app.models.ExperimentRun` for the Project's Experiment.

    Gated by ``agent_token`` for ``project_id`` and scoped to that Project. The
    agent supplies **only the workload** — ``setup`` (shell lines run first),
    ``run`` (shell lines that run the experiment), and ``metrics_path`` (where the
    run writes its metrics JSON). The server owns compute: no resource envelope
    is accepted from the agent. The named Experiment must be declared for the
    authorized Project (scoped exactly like the internal route), else a tool
    error is raised. A :class:`~app.models.RunSpec` is built from the workload
    and the run is enqueued through
    :func:`app.pipeline.enqueue.enqueue_experiment_run`. Returns the created
    run's id.

    Raises:
        ToolError: when the Project is unknown, the token does not match it, or
            the Experiment is not declared for the Project.
    """
    async with db.get_session_factory()() as session:
        project = await _authenticate(project_id, agent_token, session)
        experiment_result = await session.execute(
            select(Experiment).where(
                Experiment.id == experiment_id,
                Experiment.project_id == project.id,
            )
        )
        experiment = experiment_result.scalars().first()
        if experiment is None:
            raise ToolError("Experiment is not declared for this project")

        run_spec = RunSpec(setup=setup, run=run, metrics_path=metrics_path)
        experiment_run = await enqueue_experiment_run(
            experiment.id, variant, session, run_spec=run_spec
        )
        return experiment_run.id


@mcp.tool
async def get_experiment_result(agent_token: str, project_id: UUID, run_id: UUID) -> dict[str, Any]:
    """Return a run's status, metrics, and log pointer — the agent's debug channel.

    Gated by ``agent_token`` for ``project_id`` and scoped to that Project. Loads
    the :class:`~app.models.ExperimentRun` for ``run_id`` **only** when its
    owning Experiment belongs to the authorized Project (so a run from another
    Project is invisible), else a tool error is raised. Returns a dict of the
    run's ``status`` and ``metrics`` plus ``log_path`` — the per-run log FILE
    path the worker wrote (``ExperimentRun.artifact_ref``) — and a short
    ``log_tail``. The full log text is **never** returned inline (logs can be
    huge); the agent greps the file at ``log_path``. The tail is read from the
    log file's last lines when the path resolves to a readable file, else
    ``None``.

    Raises:
        ToolError: when the Project is unknown, the token does not match it, or
            the run does not belong to the Project.
    """
    async with db.get_session_factory()() as session:
        project = await _authenticate(project_id, agent_token, session)
        experiment_run = await session.get(ExperimentRun, run_id)
        if experiment_run is None:
            raise ToolError("Run does not belong to this project")
        experiment = await session.get(Experiment, experiment_run.experiment_id)
        if experiment is None or experiment.project_id != project.id:
            raise ToolError("Run does not belong to this project")
        return {
            "status": experiment_run.status,
            "metrics": experiment_run.metrics,
            "log_path": experiment_run.artifact_ref,
            "log_tail": _read_log_tail(experiment_run.artifact_ref),
        }


def _analysis_title(content: dict[str, Any]) -> str | None:
    """Return the stripped non-empty ``title`` (or ``paper_title``) string in ``content``."""
    for key in ("title", "paper_title"):
        value = content.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def _has_title(metadata: dict[str, Any]) -> bool:
    """Return whether ``metadata`` already carries a non-empty string ``title``."""
    title = metadata.get("title")
    return isinstance(title, str) and bool(title.strip())


@mcp.tool
async def write_analysis(agent_token: str, project_id: UUID, content: dict[str, Any]) -> None:
    """Persist one :class:`~app.models.Analysis_Result` for the Project.

    Gated by ``agent_token`` for ``project_id`` and scoped to that Project.
    ``content`` is the analysis JSONB document, persisted verbatim as the
    Project's one Analysis_Result (mirroring
    :func:`app.pipeline.orchestrator._persist_analysis`). A non-empty string
    ``title`` (or ``paper_title``) in ``content`` is also stored as the Paper's
    ``extracted_metadata["title"]`` unless the Paper already has a title.

    Raises:
        ToolError: when the Project is unknown or the token does not match it.
    """
    async with db.get_session_factory()() as session:
        project = await _authenticate(project_id, agent_token, session)
        session.add(Analysis_Result(project_id=project.id, content=content))
        title = _analysis_title(content)
        if title is not None:
            paper = (
                (await session.execute(select(Paper).where(Paper.id == project.paper_id)))
                .scalars()
                .first()
            )
            if paper is not None and not _has_title(paper.extracted_metadata):
                paper.extracted_metadata = {**paper.extracted_metadata, "title": title}
                session.add(paper)
        await session.commit()


@mcp.tool
async def record_fix(
    agent_token: str, project_id: UUID, category: FixCategory, summary: str
) -> None:
    """Persist one :class:`~app.models.Fix_Record` the agent applied to the Project.

    Gated by ``agent_token`` for ``project_id`` and scoped to that Project.
    ``category`` is a :data:`~app.models.FixCategory` value and ``summary`` is a
    non-empty string of at most 500 characters, mirroring the model's
    constraints; the length/emptiness are validated at the tool edge so a bad
    summary is a clean tool error rather than a rejected DB write.

    Raises:
        ToolError: when the Project is unknown, the token does not match it, or
            the summary is empty or longer than 500 characters.
    """
    if not summary.strip():
        raise ToolError("Fix summary must be a non-empty string")
    if len(summary) > _MAX_FIX_SUMMARY_LENGTH:
        raise ToolError(f"Fix summary must be at most {_MAX_FIX_SUMMARY_LENGTH} characters")
    async with db.get_session_factory()() as session:
        project = await _authenticate(project_id, agent_token, session)
        session.add(Fix_Record(project_id=project.id, category=category, summary=summary))
        await session.commit()


_GITHUB_URL_PREFIX = "https://github.com/"


@mcp.tool
async def write_report(
    agent_token: str,
    project_id: UUID,
    reproduced: list[UUID],
    not_reproduced: list[UUID],
    summary: str,
    rejected_for_resources: bool = False,
    rejection_reason: str | None = None,
    repo_url: str | None = None,
) -> None:
    """Persist the Project's one :class:`~app.models.Report` and drive it terminal.

    Gated by ``agent_token`` for ``project_id`` and scoped to that Project. This
    is the agent's final verdict. The ``reproduced`` / ``not_reproduced``
    Experiment id lists and ``summary`` describe the reproduction outcome.
    ``repo_url`` is the GitHub URL of the pushed, cleaned code (the fork branch);
    it is stored on the Project and carried into the Report. A value that is not
    an ``https://github.com/`` URL is a tool error.

    The status model is ``submitted → running → completed | failed | rejected``,
    so when the agent calls this the Project is in ``running`` and all three
    terminal transitions are legal:

    * **Completed verdict** (default, ``rejected_for_resources`` False): the
      Project advances ``running → completed`` and the Report is persisted via
      :func:`app.pipeline.report.persist_report` with the agent's verdict
      threaded in as a :class:`~app.pipeline.report.ReportVerdict`.
    * **Rejected verdict** (``rejected_for_resources`` True): the
      ``rejection_reason`` is recorded on the Project, it advances
      ``running → rejected``, and the Report is persisted recording
      ``rejected_for_resources`` + the reason.

    When the terminal transition is **not** legal from the Project's current
    status (e.g. the Project already reached a terminal state), a tool error is
    raised and no state is corrupted. ``persist_report`` is the single Report
    writer, so calling it more than once never creates a second Report.

    Raises:
        ToolError: when the Project is unknown, the token does not match it, or
            the requested terminal transition is illegal from the Project's
            current status.
    """
    if repo_url is not None and not repo_url.startswith(_GITHUB_URL_PREFIX):
        raise ToolError(f"repo_url must start with {_GITHUB_URL_PREFIX}")
    async with db.get_session_factory()() as session:
        project = await _authenticate(project_id, agent_token, session)
        target = "rejected" if rejected_for_resources else "completed"
        if not is_legal_transition(project.status, target):
            raise ToolError(
                f"Cannot drive project from {project.status!r} to {target!r}: "
                "illegal status transition"
            )
        if repo_url is not None:
            project.repo_url = repo_url
        if rejected_for_resources:
            project.rejection_reason = rejection_reason
            await advance_status(project, "rejected", session)
            await persist_report(project, session)
        else:
            await advance_status(project, "completed", session)
            await persist_report(
                project,
                session,
                verdict=ReportVerdict(reproduced=reproduced, not_reproduced=not_reproduced),
            )


@mcp.tool
async def set_activity(agent_token: str, project_id: UUID, activity: str) -> None:
    """Update the Project's short free-text "current activity" line (progress UI).

    Gated by ``agent_token`` for ``project_id`` and scoped to that Project.
    ``activity`` is a short human-readable line (e.g. "analyzing paper", "running
    experiment 2") the agent posts as it moves between phases, so the frontend
    can show live progress. Advisory only: it is persisted on the Project's
    ``activity`` field and never drives the status machine. An empty/whitespace
    line is a clean tool error so the UI never shows a blank activity.

    Raises:
        ToolError: when the Project is unknown, the token does not match it, or
            the activity is empty.
    """
    if not activity.strip():
        raise ToolError("Activity must be a non-empty string")
    async with db.get_session_factory()() as session:
        project = await _authenticate(project_id, agent_token, session)
        project.activity = activity
        session.add(project)
        await session.commit()


def _read_log_tail(log_path: str | None, *, max_lines: int = 20) -> str | None:
    """Return the last ``max_lines`` lines of the log file at ``log_path``.

    The debug channel surfaces only a short tail inline — the full log stays on
    disk for the agent to grep (see :func:`get_experiment_result`). Returns
    ``None`` when ``log_path`` is unset or does not resolve to a readable file,
    so a missing/unwritten log never raises; otherwise the file's trailing lines
    joined back into a string. A read error (permissions, decode) is swallowed
    to ``None`` so the debug tool never fails on the tail alone.
    """
    if log_path is None:
        return None
    path = Path(log_path)
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    lines = text.splitlines()
    return "\n".join(lines[-max_lines:])
