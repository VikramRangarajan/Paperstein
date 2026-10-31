"""Report persistence at a Project's terminal state (Task 16.1).

:func:`persist_report` is the single hand-off that writes the one
:class:`~app.models.Report` summarizing a Project's terminal outcome (Req 16.1).
It is called once per terminal transition from every path that reaches a
terminal state: the orchestrator's ``completed`` / ``failed`` / ``rejected``
transitions (:mod:`app.pipeline.orchestrator`) and the experiment queue's
per-experiment cap-breach ``rejected`` transition (:mod:`app.pipeline.queue`).
Centralizing creation in one helper means every terminal path persists exactly
one Report, derived the same way, and the ``GET /api/projects/{project_id}``
surface (Task 8.2) reads back that same row by ``project_id`` (Req 16.4).

What the Report records (Req 16.2, 16.3)
----------------------------------------
* ``reproduced`` / ``not_reproduced`` are the Experiment ids on each side of the
  per-metric comparison. How they are derived depends on the terminal path:

  - **completed (gate verdict threaded in).** The verify loop
    (:func:`app.pipeline.orchestrator._verify`) already knows, at loop exit,
    exactly which Experiments reproduced and which did not — that final-iteration
    verdict is *why* the Project completed. It hands that verdict to
    :func:`persist_report` as a :class:`ReportVerdict`, and the Report records it
    verbatim. This makes the completed Report **provably consistent with the
    gate by construction**: it is the gate's own decision, not a re-derivation.
    The earlier design re-derived the lists by picking each Experiment's "latest"
    ``fixed`` run by ``created_at`` and re-running the comparison, but
    ``created_at`` is :func:`~app.models.utc_now`-stamped to whole seconds, so
    the several ``fixed`` runs a retry loop creates within the same second share
    an identical timestamp; ``max`` over that tie returns whichever run the
    unordered ``select(...).where(experiment_id == ...)`` happened to yield
    first, so a stale early-mismatch run could be chosen over the final
    reproducing one and the Report could contradict the gate (Req 16.2). Passing
    the gate's verdict removes that dependence on ordering/ties entirely.
  - **failed / rejected / queue cap-breach (no gate verdict).** These terminals
    had no verification gate to supply a verdict, so ``verdict`` is not passed
    and the Report falls back to reading the persisted runs back
    (:func:`_classify_experiments`): for each Experiment with both a ``fixed``
    and a ``baseline`` run it classifies via
    :func:`app.pipeline.verify.reproduced` at ``rtol``. A ``failed`` Project that
    never reached verification has no ``fixed`` run, so both lists come out empty
    (see below); a queue cap-breach may have ``baseline`` runs but no ``fixed``
    counterpart, so those Experiments are omitted from both lists.
* ``repo_url`` is the cleaned/acquired repository URL the agent reported, taken
  from ``project.repo_url`` (``None`` when acquisition never happened).
* ``rejected_for_resources`` is ``True`` exactly when the Project is in the
  ``rejected`` terminal state, carrying the Project's ``rejection_reason``
  (Req 16.3); ``False`` for ``completed`` / ``failed``.
* ``summary`` is a short human-readable one-liner describing the terminal
  outcome and the reproduction tally.

Spec-interpretation choices (not pinned verbatim by design.md)
--------------------------------------------------------------
Design.md pins the Report's fields and that a ``completed`` Report lists
reproduced vs not-reproduced from the per-metric comparisons, and a ``rejected``
Report records ``rejected_for_resources`` + ``rejection_reason``. It does not
spell out ``reproduced``/``not_reproduced`` for the non-``completed`` terminals,
so the minimal, consistent choice is taken and documented here:

* **The completed Report equals the verify gate's verdict (Req 16.2).** Rather
  than re-deriving the lists from ambiguous row ordering, the ``completed`` path
  threads the gate's final-iteration verdict (:class:`ReportVerdict`) in; the
  Report then cannot disagree with the gate about which Experiments reproduced.

* **failed / rejected derive from whatever runs exist.** The same read-back
  comparison is applied regardless of terminal state. A ``failed`` Project that
  never reached verification (error/timeout before any ``fixed`` run) has no
  Experiment with both variants, so both lists come out empty — which is the
  truthful statement that nothing was verified. An agent-``rejected`` Project
  (capability gap right after analysis) likewise has no runs and yields empty
  lists. A queue-cap-``rejected`` Project may have persisted ``baseline`` runs
  but no ``fixed`` counterpart, so those Experiments are neither reproduced nor
  not-reproduced (there is no comparison to make) and are omitted from both
  lists. This keeps the two lists meaning exactly "compared and matched" vs
  "compared and did not match", never conflating "not compared" with "did not
  reproduce".
* **An Experiment is counted only when it has both a baseline and a fixed run.**
  The comparison is defined pairwise; an Experiment missing either side has no
  comparison and appears in neither list. The latest run of each variant is used
  when (defensively) more than one exists.
"""

from dataclasses import dataclass, field
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.models import Experiment, ExperimentRun, Project, Report
from app.pipeline.verify import DEFAULT_RTOL, reproduced


@dataclass(frozen=True)
class ReportVerdict:
    """The verify gate's final per-experiment reproduction verdict.

    Threaded from :func:`app.pipeline.orchestrator._verify` into
    :func:`persist_report` on the ``completed`` path so the Report records the
    gate's actual decision rather than re-deriving it from the persisted runs
    (which is ambiguous on whole-second ``created_at`` ties / unordered query
    order — see the module docstring). ``reproduced`` and ``not_reproduced`` are
    the Experiment ids the gate's final iteration classified on each side; an
    Experiment the gate never compared (no ``config_found`` baseline) appears in
    neither.
    """

    reproduced: list[UUID] = field(default_factory=list)
    not_reproduced: list[UUID] = field(default_factory=list)


async def persist_report(
    project: Project,
    session: AsyncSession,
    *,
    rtol: float = DEFAULT_RTOL,
    verdict: ReportVerdict | None = None,
) -> None:
    """Persist the one :class:`~app.models.Report` for ``project``'s terminal state.

    Called once per terminal transition (``completed`` / ``failed`` /
    ``rejected``) from the orchestrator and the queue's cap-breach path.

    ``reproduced`` / ``not_reproduced`` come from one of two sources:

    * When the caller passes the verify gate's final-iteration ``verdict`` (the
      ``completed`` path in :func:`app.pipeline.orchestrator._verify`), the
      Report records that verdict verbatim, so it is **provably consistent with
      the gate** and does not depend on re-deriving "the latest fixed run" from
      ambiguous row ordering / whole-second timestamp ties (Req 16.2).
    * When no ``verdict`` is given (the ``failed`` / ``rejected`` orchestrator
      paths and the queue cap-breach path, none of which ran a verification
      gate), the lists are derived by reading the persisted ExperimentRuns back
      and applying the per-metric comparison
      (:func:`app.pipeline.verify.reproduced` at ``rtol``) to each Experiment
      with both a ``fixed`` and a ``baseline`` run — which yields empty lists
      when nothing was verified (see :func:`_classify_experiments`).

    ``repo_url`` is taken from the Project, ``rejected_for_resources`` +
    ``rejection_reason`` are set when the Project is ``rejected`` (Req 16.3), and
    a human-readable ``summary`` is written.

    Exactly one Report per Project (Req 16.1): the ``Report.project_id`` column is
    unique, and this helper additionally guards against a duplicate by returning
    early when a Report already exists for the Project — so a path that could be
    reached more than once (e.g. a late queue breach after the orchestrator
    already finalized) never creates a second row.
    """
    existing = await session.execute(select(Report).where(Report.project_id == project.id))
    if existing.scalars().first() is not None:
        # A Report already exists for this Project; never create a second
        # (Req 16.1, also guarded by the unique project_id constraint).
        return

    if verdict is not None:
        # The gate supplied its final verdict (completed path): record it
        # verbatim so the Report cannot disagree with the gate (Req 16.2).
        reproduced_ids = list(verdict.reproduced)
        not_reproduced_ids = list(verdict.not_reproduced)
    else:
        # No gate verdict (failed / rejected / queue cap-breach): fall back to
        # reading the persisted runs back.
        reproduced_ids, not_reproduced_ids = await _classify_experiments(project.id, session, rtol)
    rejected_for_resources = project.status == "rejected"

    report = Report(
        project_id=project.id,
        reproduced=reproduced_ids,
        not_reproduced=not_reproduced_ids,
        repo_url=project.repo_url,
        rejected_for_resources=rejected_for_resources,
        rejection_reason=project.rejection_reason if rejected_for_resources else None,
        summary=_build_summary(
            project,
            reproduced_ids,
            not_reproduced_ids,
            rejected_for_resources=rejected_for_resources,
        ),
    )
    session.add(report)
    await session.commit()


async def _classify_experiments(
    project_id: UUID, session: AsyncSession, rtol: float
) -> tuple[list[UUID], list[UUID]]:
    """Return ``(reproduced, not_reproduced)`` Experiment ids for ``project_id``.

    The read-back fallback used only when no gate ``verdict`` is threaded in
    (the ``failed`` / ``rejected`` / queue cap-breach terminals, which ran no
    verification gate — see :func:`persist_report`). Loads the Project's
    Experiments and their ExperimentRuns, pairs each Experiment's ``fixed`` run
    against its ``baseline`` run, and classifies it via
    :func:`app.pipeline.verify.reproduced` at ``rtol``. An Experiment missing
    either variant has no comparison and is placed in neither list (see the
    module docstring), so the two lists together mean exactly "compared and
    matched" vs "compared and did not match".

    These non-completed terminals never create more than one ``fixed`` run per
    Experiment (the retry loop that could create several only runs on the path
    to ``completed``, which threads its verdict instead), so there is no
    whole-second ``created_at`` tie to break here; :func:`_latest` is applied
    defensively for a singular run of each variant.
    """
    experiments_result = await session.execute(
        select(Experiment).where(Experiment.project_id == project_id)
    )
    experiments = list(experiments_result.scalars().all())

    reproduced_ids: list[UUID] = []
    not_reproduced_ids: list[UUID] = []
    for experiment in experiments:
        runs_result = await session.execute(
            select(ExperimentRun).where(ExperimentRun.experiment_id == experiment.id)
        )
        runs = list(runs_result.scalars().all())
        baseline = _latest(runs, "baseline")
        fixed = _latest(runs, "fixed")
        if baseline is None or fixed is None:
            # No pairwise comparison exists for this Experiment; it belongs to
            # neither list.
            continue
        if reproduced(fixed.metrics, baseline.metrics, rtol):
            reproduced_ids.append(experiment.id)
        else:
            not_reproduced_ids.append(experiment.id)
    return reproduced_ids, not_reproduced_ids


def _latest(runs: list[ExperimentRun], variant: str) -> ExperimentRun | None:
    """Return the most recently created ``variant`` run, or ``None`` when absent.

    Used only by the read-back fallback (:func:`_classify_experiments`), on the
    non-completed terminals that create at most one ``fixed`` and one
    ``baseline`` run per Experiment — so there is no whole-second ``created_at``
    tie to break and ``max`` by ``created_at`` is unambiguous. The completed
    path does not use this: it threads the gate's verdict in, which is the only
    reproduction classification that must survive the retry loop's several
    same-second ``fixed`` runs (see the module docstring).
    """
    candidates = [run for run in runs if run.variant == variant]
    if not candidates:
        return None
    return max(candidates, key=lambda run: run.created_at)


def _build_summary(
    project: Project,
    reproduced_ids: list[UUID],
    not_reproduced_ids: list[UUID],
    *,
    rejected_for_resources: bool,
) -> str:
    """Return a short human-readable summary of the terminal outcome.

    States the terminal status and, when the Project was ``rejected`` for
    resources, the rejection reason; otherwise reports the reproduction tally
    (how many Experiments reproduced out of how many were compared). Kept to a
    single line so it renders cleanly wherever the Report surfaces.
    """
    if rejected_for_resources:
        reason = project.rejection_reason or "insufficient compute resources"
        return f"Project rejected for resources: {reason}"
    compared = len(reproduced_ids) + len(not_reproduced_ids)
    tally = f"{len(reproduced_ids)} of {compared} experiment(s) reproduced"
    if project.status == "completed":
        return f"Reproduction completed: {tally}."
    return f"Project {project.status}: {tally}."
