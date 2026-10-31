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

Scope through Task 15.3 is the happy-path progression, the two credential
preconditions, the single end-to-end agent-pipeline wall-clock budget/timeout,
the three-way :class:`~app.pipeline.agent.AgentResult` branching
(success / rejection / error), and the verification loop (gate + bounded
retries) that carries a successful Project from ``fixing`` through ``verifying``
to the ``completed`` terminal. The DAG drives the agent and branches on its
reported outcome:

* The whole agent chain (analysis + repo acquisition + fixup) runs under one
  configurable end-to-end budget (:data:`DEFAULT_AGENT_PIPELINE_BUDGET_SECONDS`,
  default 3600s); exceeding it moves the Project to ``failed`` with a timeout
  ``error_message`` and cancels the agent (Req 2.4). This budget is independent
  of the per-experiment wall-clock cap in :mod:`app.pipeline.queue` — they are
  two separately configurable caps and must not share a constant (Req 13.4,
  15.4).
* An agent-reported **rejection** (the experiments need a GPU / are too heavy for
  this CPU-only demo) moves the Project to ``rejected`` with the
  ``rejection_reason`` and persists no partial data (Req 15.1, 15.3, 15.4).
* An agent-reported **error** (a malformed/incomplete analysis, a failed fix
  operation, or any other inability to complete) moves the Project to ``failed``
  with an ``error_message`` and persists no ``Analysis_Result`` (Req 2.5); any
  ``Fix_Record``\\ s already persisted for the Project are retained, never
  rolled back (Req 4.6).

On the SUCCESS path the agent returns a well-formed
:class:`~app.pipeline.agent.AgentResult` and the DAG advances:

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
4. **verifying** (Req 14.1): once the baseline runs finish and fixup completes,
   ``fixing → verifying``. The orchestrator re-runs the *same* ``config_found``
   Experiments on the fixed code — ``fixed``-variant ExperimentRuns through the
   same serialized experiment-queue seam — and compares each ``fixed`` run's
   metrics to its ``baseline`` counterpart via
   :func:`app.pipeline.verify.reproduced` (Req 14.2). On a mismatch with retries
   remaining it lets the agent fix the introduced bug and re-runs the affected
   experiments, bounded by :data:`DEFAULT_MAX_VERIFY_RETRIES` (Req 14.3).
   ``verifying → completed`` once every experiment reproduced *or* the retry
   budget is exhausted without an unrecoverable error (Req 14.4); an
   unrecoverable error during verification (the agent reports a rejection/error
   on a re-fix) moves the Project to ``failed``.

Every status change goes through :func:`app.pipeline.status.advance_status`, the
single legal-transition gate (Property 1).

Design interpretation (queue synchronization + agent re-fix seam)
-----------------------------------------------------------------
Two points are not pinned verbatim by design.md; the minimal, design-consistent
choices are documented here so they stay substitutable and reviewable:

* **Queue synchronization is deterministic via the queue's await point.** Both
  the baseline fan-out (Track A) and each verification re-run enqueue runs
  through :func:`app.pipeline.enqueue.enqueue_experiment_run` and then
  ``await get_experiment_queue().join()`` so the orchestrator blocks until the
  single consumer has fully processed every enqueued run (Req 14.1 "when the
  baseline ExperimentRuns finish"). No busy-waiting and no real sleeping: the
  queue's :meth:`~app.pipeline.queue.ExperimentQueue.join` is the completion
  signal, after which the orchestrator forces a fresh DB load
  (``session.refresh``) of each run row before reading its final persisted
  metrics/status — the rows live in the orchestrator session's identity map and
  the factory uses ``expire_on_commit=False``, so without the refresh the
  re-read would return the stale pre-queue instance (see :func:`_verify`). The
  ``verifying`` transition happens only after the baseline runs have joined.
* **The agent re-fix step re-invokes the existing ``run`` seam.** The
  :class:`~app.pipeline.agent.AgentRunner` Protocol exposes only ``run`` (Task
  13); design.md describes the retry as "the agent fixes the introduced bug and
  re-runs" without defining a new seam method. So the bounded retry re-invokes
  ``get_agent_runner().run(ctx)`` as the fix signal rather than adding a
  Protocol method: a re-invocation that *succeeds* means the bug was fixed and
  the affected experiments are re-run; a re-invocation reporting a rejection or
  an error is an **unrecoverable** verification error and moves the Project to
  ``failed`` (consistent with 15.2's agent-outcome handling). The retry does not
  re-persist analysis/experiments/repository — those were already persisted on
  the success path and the retry only re-runs the fixed experiments. The loop is
  bounded by :data:`DEFAULT_MAX_VERIFY_RETRIES` and strictly deterministic.
"""

import asyncio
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
    ExperimentRun,
    Fix_Record,
    Paper,
    Project,
    Repository_Reference,
    utc_now,
)
from app.pipeline.agent import AgentContext, AgentResult
from app.pipeline.enqueue import enqueue_experiment_run
from app.pipeline.providers import get_agent_runner, get_experiment_queue
from app.pipeline.report import ReportVerdict, persist_report
from app.pipeline.status import advance_status, is_terminal
from app.pipeline.verify import DEFAULT_RTOL, reproduced

# The working directory the agent container mounts the acquired repository into.
# The orchestrator only needs a stable path to hand the agent through the
# AgentContext; the real container launch (Task 20) binds it to a host path.
_AGENT_MOUNT = Path("/workspace/repo")

DEFAULT_AGENT_PIPELINE_BUDGET_SECONDS: float = 3600.0
"""Default end-to-end agent-pipeline wall-clock budget in seconds (1 hour).

Bounds the *whole* agent chain — analysis, repository acquisition, and fixup —
as a single :meth:`~app.pipeline.agent.AgentRunner.run` call wrapped in
:func:`asyncio.wait_for`; exceeding it moves the Project to ``failed`` with a
timeout ``error_message`` (Req 2.4). It is **independent** of
:data:`app.pipeline.queue.DEFAULT_EXPERIMENT_WALLCLOCK_SECONDS`, the
per-experiment cap: the two budgets happen to share the 1-hour default but are
separate, separately configurable concepts and deliberately do not reuse the
same constant (Req 13.4, 15.4)."""

DEFAULT_MAX_VERIFY_RETRIES: int = 3
"""Default maximum number of verify-loop fix-and-re-run retries (Req 14.3).

Bounds how many times the verification gate lets the agent fix the introduced
bug and re-run the affected experiments after a mismatch. The loop runs the
fixed experiments once, then retries at most this many additional times; once
the retry budget is exhausted without every experiment reproducing (and without
an unrecoverable agent error) the Project still reaches ``completed`` (Req 14.4)
— the non-reproduction is recorded on the ``fixed`` runs and surfaced in the
Report (Task 16), not as a ``failed`` status. Configurable per
:func:`run_pipeline` call via ``max_verify_retries``; the retry *iteration
number* is intentionally not persisted (design: retry iterations stay
in-memory)."""


def _mint_agent_token() -> str:
    """Return a fresh, unguessable per-project agent token (Req 17.2).

    The agent presents this token to ``POST /api/internal/experiments`` and the
    internal gate validates it against the value stored on the Project's
    ``project_metadata['agent_token']`` slot. The real container-launch minting
    is Task 20; this is the minimal seam that stores a generated token where the
    internal gate reads it, so the agent's submissions validate now.
    """
    return secrets.token_urlsafe(32)


async def run_pipeline(
    project_id: UUID,
    started_by_user_id: UUID,
    *,
    agent_budget_seconds: float = DEFAULT_AGENT_PIPELINE_BUDGET_SECONDS,
    max_verify_retries: int = DEFAULT_MAX_VERIFY_RETRIES,
    rtol: float = DEFAULT_RTOL,
) -> None:
    """Drive the Project identified by ``project_id`` through the lifecycle DAG.

    The background ``asyncio`` entry point (scheduled by
    :func:`app.pipeline.launch.launch_pipeline`). Opens its own session from the
    :func:`app.db.get_session_factory` seam and advances the Project
    ``submitted → analyzing → forking → fixing`` for the happy path, failing
    before the agent runs when ``KIRO_API_KEY`` is absent/empty (Req 2.6) and at
    acquisition when ``GITHUB_TOKEN`` is absent/empty (Req 3.5). ``started_by_user_id``
    is the User who submitted the Project; it attributes the recorded
    :class:`~app.models.AgentSession` (Req 18.1, 18.4). ``agent_budget_seconds``
    is the configurable end-to-end agent-pipeline wall-clock budget bounding the
    single agent call (default :data:`DEFAULT_AGENT_PIPELINE_BUDGET_SECONDS`,
    independent of the per-experiment cap). ``max_verify_retries`` bounds the
    verification loop's fix-and-re-run retries (default
    :data:`DEFAULT_MAX_VERIFY_RETRIES`) and ``rtol`` is the configurable
    per-metric relative tolerance the gate compares with (default
    :data:`app.pipeline.verify.DEFAULT_RTOL`). A ``project_id`` that no longer
    resolves to a row is a no-op.
    """
    async with db.get_session_factory()() as session:
        project = await session.get(Project, project_id)
        if project is None:
            return
        await _drive(
            project,
            started_by_user_id,
            session,
            agent_budget_seconds,
            max_verify_retries=max_verify_retries,
            rtol=rtol,
        )


async def _drive(
    project: Project,
    started_by_user_id: UUID,
    session: AsyncSession,
    agent_budget_seconds: float,
    *,
    max_verify_retries: int,
    rtol: float,
) -> None:
    """Advance ``project`` through analyzing → forking → fixing on the happy path.

    Enforces the two credential preconditions, invokes the agent once under the
    end-to-end budget, then branches on its reported outcome (success /
    rejection / error). On the success path it continues past the fixing fan-out
    through the verification loop to the ``completed`` terminal. Each stage is a
    small helper so the DAG stays readable. ``max_verify_retries`` and ``rtol``
    configure the verification gate.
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
    ctx = AgentContext(
        project_id=project.id,
        paper_source_ref=source_ref,
        agent_token=token,
        mount_path=str(_AGENT_MOUNT),
    )

    # --- agent-pipeline budget (Req 2.4, independent of the per-experiment cap) -
    # The whole agent chain (analysis + acquisition + fixup) is one call bounded
    # by the single end-to-end budget. On timeout, ``wait_for`` cancels the agent
    # and the Project fails with a timeout message; no partial data is persisted
    # because the result never arrived.
    try:
        result = await asyncio.wait_for(get_agent_runner().run(ctx), timeout=agent_budget_seconds)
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

    # --- agent-outcome branching (Req 15.1/15.3, 2.5) ------------------------
    # The AgentResult validator guarantees exactly one of success / rejection /
    # error, so the three branches are mutually exclusive.
    if result.rejection_reason is not None:
        # Capability gap (needs a GPU / too heavy): a distinct terminal state
        # from ``failed`` reached via the legal analyzing→rejected edge. The
        # validator guarantees the result carries no partial success data, so
        # nothing is persisted (no Analysis_Result, experiments, repo, fixes).
        await _reject(project, session, rejection_reason=result.rejection_reason)
        return
    if result.error is not None:
        # The agent could not complete (malformed/incomplete analysis, a failed
        # fix operation, ...). Fail with the reported cause and persist no
        # Analysis_Result (Req 2.5). Any Fix_Records already persisted for the
        # Project are retained — ``_fail`` never rolls records back (Req 4.6).
        await _fail(
            project,
            session,
            error_message=f"The agent run did not complete: {result.error}",
        )
        return

    # --- SUCCESS: persist analysis + experiments (Req 2.3, 12.1, 12.2) -------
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
    baseline_runs = await _enqueue_baseline_runs(project, result, session)
    await _persist_fix_records(project, result, session)

    # Track A's baseline runs execute asynchronously on the single queue
    # consumer; block until every enqueued run has been fully processed before
    # moving on, so the baseline metrics are final before verification compares
    # against them (Req 14.1, "when the baseline ExperimentRuns finish").
    await get_experiment_queue().join()

    # Cross-session freshness for the PROJECT itself (blocking correctness).
    # A ``baseline`` run that trips the per-experiment cap drives its owning
    # Project ``fixing → rejected`` from the queue consumer's **own** per-run
    # session (:meth:`app.pipeline.queue.ExperimentQueue._reject`), persisting
    # the resource-rejection Report there. Because this orchestrator session
    # holds ``project`` in its identity map and the shared factory uses
    # ``expire_on_commit=False``, ``project.status`` here is still the stale
    # in-memory ``fixing`` until we re-read it — the same staleness we already
    # correct for ExperimentRun rows (see ``_final_metrics``/``_rerun_fixed``),
    # but never applied to the Project after the baseline join. Refresh it so we
    # observe the status the queue consumer committed.
    await session.refresh(project)
    if is_terminal(project.status):
        # The queue's cap-breach path already drove the Project to a terminal
        # state and persisted its one Report; the orchestrator must not override
        # that committed outcome. Short-circuit instead of attempting
        # ``fixing → verifying`` (which the stale read would otherwise treat as
        # legal and wrongly carry the Project on to ``completed``).
        return

    # --- verifying: gate + bounded retries (Req 14.1–14.4) -------------------
    # Only reached when the Project is still legitimately ``fixing`` after the
    # baseline runs (the happy path and any non-cap-breach outcome).
    await _verify(project, ctx, session, baseline_runs, max_verify_retries, rtol)


async def _verify(
    project: Project,
    ctx: AgentContext,
    session: AsyncSession,
    baseline_runs: list[ExperimentRun],
    max_verify_retries: int,
    rtol: float,
) -> None:
    """Run the verification gate and bounded retry loop, then terminate.

    Transitions ``fixing → verifying`` (Req 14.1) and re-runs the same
    ``config_found`` Experiments that produced the baseline runs on the fixed
    code, producing ``fixed``-variant ExperimentRuns through the serialized
    experiment-queue seam. After each batch of fixed runs joins, every fixed run
    is compared to its ``baseline`` counterpart via
    :func:`app.pipeline.verify.reproduced` (Req 14.2). While some experiment did
    not reproduce and retries remain, the agent is re-invoked through its ``run``
    seam to fix the introduced bug (the documented re-fix interpretation): a
    successful re-invocation re-runs the affected experiments, while a rejection
    or error reported by the re-invocation is an **unrecoverable** verification
    error and moves the Project to ``failed``. The loop ends at ``completed``
    when every experiment reproduced or the retry budget is exhausted without an
    unrecoverable error (Req 14.4) — exhaustion still completes, leaving the
    non-reproduction recorded on the fixed runs rather than failing.

    When Track A enqueued no baseline runs (no ``config_found`` experiment),
    there is nothing to reproduce: the gate is vacuously satisfied and the
    Project advances straight to ``completed``.

    Precondition: the Project is still in ``fixing``. ``_drive`` refreshes the
    Project from the DB after the baseline join and short-circuits before
    calling this helper when the queue's cap-breach path already drove the
    Project to a terminal state, so ``_verify`` only ever runs the legal
    ``fixing → verifying`` transition and never has to re-check for a
    queue-committed terminal (see ``_drive``).

    Cross-session freshness (blocking correctness)
    ----------------------------------------------
    The baseline/fixed ExperimentRun rows are created on *this* orchestrator
    session (:func:`app.pipeline.enqueue.enqueue_experiment_run` adds/commits
    them here), so they live in this session's SQLAlchemy identity map. The
    queue consumer executes each run and writes the worker's real metrics/status
    from its **own** per-run session. Because the shared session factory is built
    with ``expire_on_commit=False`` (:func:`app.db.create_session_factory`), a
    later ``session.get(ExperimentRun, run.id)`` on this session would return the
    stale identity-mapped instance (status ``queued``, metrics ``{}``) rather
    than the consumer's persisted results. So every post-``join`` read of a run's
    metrics/status (:func:`_final_metrics`, :func:`_rerun_fixed`) forces a fresh
    DB load via ``session.refresh`` before reading. Without that fresh read the
    gate would compare empty metrics (never reproduces), burn the whole retry
    budget on spurious re-fixes, and record empty metrics on the fixed runs for
    the Task 16 Report.

    Verification-phase capability breach counts as a non-reproduction
    -----------------------------------------------------------------
    A ``fixed``-variant run that trips the per-experiment cap/timeout is routed
    by the queue (:meth:`app.pipeline.queue.ExperimentQueue._reject`) down the
    Project→``rejected`` guard path. ``verifying → rejected`` is **not** a legal
    transition (see :data:`app.pipeline.status.LEGAL_TRANSITIONS`:
    ``verifying`` only advances to ``completed``/``failed``), so the guard
    refuses the illegal transition and leaves the run ``failed`` with empty
    metrics. The verify gate then legitimately treats that run as a
    non-reproduction and spends a retry toward ``completed`` — it is **not** a
    separate ``rejected``/``failed`` route for the Project. This is a deliberate
    choice: a capability breach discovered during verification is reproduction
    data (the fixed code could not be reproduced within budget), not a fresh
    analysis-time rejection. The behavior is intentionally left as-is here;
    re-routing a verifying-phase breach is out of scope (Task 16/beyond may
    revisit).

    The Report's verdict is the gate's own decision (Req 16.2)
    ----------------------------------------------------------
    On reaching ``completed`` the loop already knows, from its final iteration,
    exactly which Experiments reproduced and which did not: ``pending`` holds the
    non-reproduced ids and the rest of the baseline set reproduced. That verdict
    is handed to :func:`app.pipeline.report.persist_report` as a
    :class:`~app.pipeline.report.ReportVerdict` so the persisted Report records
    the gate's own classification verbatim. This is deliberately *not* re-derived
    by :func:`persist_report` from the persisted runs: the retry loop creates one
    ``fixed`` run per iteration and successive retries fire within the same whole
    second, so those runs share an identical :func:`~app.models.utc_now`
    ``created_at``; picking "the latest fixed run" by ``created_at`` would break
    that tie by unordered query-row order and could select a stale early-mismatch
    run, recording an Experiment as not-reproduced even though a later run
    reproduced and drove the Project to ``completed``. Threading the verdict makes
    the Report provably consistent with the gate, independent of row ordering or
    timestamp ties.
    """
    await advance_status(project, "verifying", session)

    # Map each baseline run to its Experiment so a fixed re-run can be enqueued
    # for the same Experiment and compared to the right baseline metrics. The
    # queue consumer ran each baseline in its own session, so force a fresh DB
    # load of the final persisted metrics off the row rather than trusting the
    # stale identity-mapped instance from enqueue time (see docstring).
    baseline_metrics = {
        run.experiment_id: await _final_metrics(run, session) for run in baseline_runs
    }

    # The full set of Experiments the gate must reproduce (every config_found
    # baseline), preserved so the final verdict can name the reproduced ones as
    # "all of them minus whatever is still pending at loop exit".
    all_experiment_ids = [run.experiment_id for run in baseline_runs]
    # The experiments still awaiting reproduction this iteration; initially all
    # of them. Exhausting this set (every one within tolerance) completes.
    pending = list(all_experiment_ids)
    retries_left = max_verify_retries
    while pending:
        fixed_runs = await _rerun_fixed(pending, session)
        pending = [
            run.experiment_id
            for run in fixed_runs
            if not reproduced(run.metrics, baseline_metrics[run.experiment_id], rtol)
        ]
        if not pending:
            break
        if retries_left <= 0:
            # Retries exhausted without reproduction and without an
            # unrecoverable error: still complete (Req 14.4). The non-reproduced
            # fixed runs stay persisted for the Report (Task 16).
            break
        retries_left -= 1
        # The agent fixes the introduced bug (documented re-fix seam: re-invoke
        # run). A rejection/error here is an unrecoverable verification error.
        retry_result = await get_agent_runner().run(ctx)
        if not retry_result.succeeded():
            cause = retry_result.rejection_reason or retry_result.error
            await _fail(
                project,
                session,
                error_message=f"Verification re-fix did not complete: {cause}",
            )
            return

    await advance_status(project, "completed", session)
    # Terminal state reached: persist the one Report (Req 16.1). Hand the gate's
    # OWN final-iteration verdict to persist_report rather than letting it
    # re-derive the lists from the persisted runs: ``pending`` holds exactly the
    # Experiments that did NOT reproduce on the final iteration (a mismatch this
    # pass, or still mismatching when the retry budget was exhausted), so the
    # rest reproduced. Threading this verdict makes the Report provably
    # consistent with the gate and immune to the whole-second ``created_at``
    # tie / unordered-query ambiguity that a timestamp-based "latest fixed run"
    # selection would suffer when a retry created several fixed runs in the same
    # second (Req 16.2).
    not_reproduced_ids = pending
    reproduced_ids = [
        experiment_id for experiment_id in all_experiment_ids if experiment_id not in pending
    ]
    verdict = ReportVerdict(reproduced=reproduced_ids, not_reproduced=not_reproduced_ids)
    await persist_report(project, session, rtol=rtol, verdict=verdict)


async def _rerun_fixed(experiment_ids: list[UUID], session: AsyncSession) -> list[ExperimentRun]:
    """Enqueue a ``fixed``-variant run per experiment, await the queue, return them.

    Creates and enqueues one ``fixed``-variant :class:`~app.models.ExperimentRun`
    for each Experiment id through :func:`app.pipeline.enqueue.enqueue_experiment_run`
    (the same serialized queue + WorkerPool seam the baseline runs use, so each
    fixed run is bounded by the per-experiment cap), blocks on the queue's
    :meth:`~app.pipeline.queue.ExperimentQueue.join` until every run has been
    processed, then forces a fresh DB load of each run's final persisted
    metrics/status so the comparison sees the worker's captured results rather
    than the stale identity-mapped instance from enqueue time (Req 13.1, 14.1;
    see :func:`_verify` for the cross-session freshness rationale).
    """
    runs = [
        await enqueue_experiment_run(experiment_id, "fixed", session)
        for experiment_id in experiment_ids
    ]
    await get_experiment_queue().join()
    for run in runs:
        # ``refresh`` re-queries the DB and overwrites the stale identity-mapped
        # attributes with the consumer's persisted metrics/status in place.
        await session.refresh(run)
    return runs


async def _final_metrics(run: ExperimentRun, session: AsyncSession) -> dict[str, float]:
    """Return ``run``'s final persisted metrics after the queue has processed it.

    The queue consumer executes each run in its own session and stamps the
    captured metrics onto the row; the orchestrator holds a separate,
    identity-mapped instance whose attributes are not expired on commit
    (``expire_on_commit=False``). ``session.refresh`` re-queries the DB and
    overwrites the stale attributes in place, so the returned ``metrics`` are the
    worker's captured results rather than the empty map from enqueue time (see
    :func:`_verify` for the cross-session freshness rationale).
    """
    await session.refresh(run)
    return run.metrics


async def _fail(project: Project, session: AsyncSession, *, error_message: str) -> None:
    """Move ``project`` to ``failed`` with ``error_message`` through the gate.

    Persists a descriptive ``error_message`` and routes the terminal transition
    through :func:`advance_status`; ``failed`` is a legal successor of every
    working stage (``analyzing``, ``forking``, ``fixing``, ``verifying``), so
    this is valid from the KIRO_API_KEY precondition (``analyzing``), the budget
    timeout and the agent-error branch (``analyzing``), the GITHUB_TOKEN
    precondition (``forking``), and the unrecoverable verification-error branch
    (``verifying``, Req 14.4). It only sets the terminal status and message: it
    never deletes or rolls back records, so any Fix_Records already persisted for
    the Project are retained on a fix-operation failure (Req 4.6). On reaching
    the ``failed`` terminal it persists the one Report for the Project
    (:func:`app.pipeline.report.persist_report`, Req 16.1).
    """
    project.error_message = error_message
    await advance_status(project, "failed", session)
    # Terminal state reached: persist the one Report for the failed Project
    # (Req 16.1). A Project that failed before verification has no fixed runs, so
    # its reproduced/not_reproduced lists come out empty (see persist_report).
    await persist_report(project, session)


async def _reject(project: Project, session: AsyncSession, *, rejection_reason: str) -> None:
    """Move ``project`` to ``rejected`` with ``rejection_reason`` through the gate.

    Records the capability gap and routes the terminal transition through
    :func:`advance_status`. The agent reports a rejection right after analysis,
    so this is reached via the legal ``analyzing → rejected`` edge. ``rejected``
    is a distinct terminal state from ``failed`` (Req 15.3, 15.4): it carries a
    ``rejection_reason`` rather than an error and persists no partial success
    data (the AgentResult validator already guarantees a rejection result has
    none). On reaching the ``rejected`` terminal it persists the one Report for
    the Project recording ``rejected_for_resources`` + ``rejection_reason``
    (:func:`app.pipeline.report.persist_report`, Req 16.1, 16.3).
    """
    project.rejection_reason = rejection_reason
    await advance_status(project, "rejected", session)
    # Terminal state reached: persist the one Report recording the capability
    # gap with rejected_for_resources + rejection_reason (Req 16.1, 16.3).
    await persist_report(project, session)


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
) -> list[ExperimentRun]:
    """Fan out Track A: enqueue a baseline run for each ``config_found`` experiment.

    For every Experiment the agent reported with ``config_found`` set, creates
    and enqueues a ``baseline``-variant :class:`~app.models.ExperimentRun`
    through :func:`app.pipeline.enqueue.enqueue_experiment_run`, so the single
    serialized queue consumer runs each baseline one at a time (Req 13.1).
    Experiments without a located config are skipped: no baseline run is
    enqueued for them. Returns the created baseline runs (empty when no
    ``config_found`` experiment exists) so the verification gate knows which
    Experiments to reproduce and which baseline metrics to compare against.
    """
    config_found_names = {spec.name for spec in result.experiments if spec.config_found}
    if not config_found_names:
        return []
    experiments = await _load_project_experiments(project.id, session)
    return [
        await enqueue_experiment_run(experiment.id, "baseline", session)
        for experiment in experiments
        if experiment.name in config_found_names
    ]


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
