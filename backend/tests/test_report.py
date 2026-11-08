"""Unit tests for :func:`app.pipeline.report.persist_report`.

PR C retired the orchestrator's verify/report machinery, so the Report writer is
now driven only from the MCP ``write_report`` tool (the gate-verdict path) and
the queue's cap-breach path (the read-back fallback). These focused tests pin
every branch of :func:`persist_report` directly, DB-free, over the shared
in-memory store: the idempotency guard, the threaded-verdict path, the read-back
fallback (an Experiment that reproduced, one that did not, and one missing a
variant that is omitted from both lists), and each summary branch.
"""

from __future__ import annotations

from uuid import uuid4

import pytest

from app import db
from app.models import Experiment, ExperimentRun, Project, Report, utc_now
from app.pipeline.report import ReportVerdict, persist_report
from tests.e2e_support import FakeSessionFactory, Store


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture
def store(monkeypatch: pytest.MonkeyPatch) -> Store:
    store = Store()
    factory = FakeSessionFactory(store)
    monkeypatch.setattr(db, "get_session_factory", lambda: factory)
    return store


def _project(store: Store, *, status: str = "completed") -> Project:
    project = Project(
        name="demo",
        team_id=uuid4(),
        paper_id=uuid4(),
        created_by_user_id=uuid4(),
        status=status,  # type: ignore[arg-type]
    )
    store.projects[project.id] = project
    return project


def _experiment(store: Store, project: Project) -> Experiment:
    experiment = Experiment(project_id=project.id, name="exp", number=1)
    store.experiments[experiment.id] = experiment
    return experiment


def _run(store: Store, experiment: Experiment, variant: str, metrics: dict[str, float]) -> None:
    run = ExperimentRun(
        experiment_id=experiment.id,
        variant=variant,  # type: ignore[arg-type]
        status="succeeded",
        metrics=metrics,
        created_at=utc_now(),
    )
    store.runs[run.id] = run


@pytest.mark.anyio
async def test_verdict_path_records_the_gate_verdict_verbatim(store: Store) -> None:
    project = _project(store, status="completed")
    experiment = _experiment(store, project)
    async with db.get_session_factory()() as session:
        p = await session.get(Project, project.id)
        await persist_report(
            p,  # type: ignore[arg-type]
            session,
            verdict=ReportVerdict(reproduced=[experiment.id], not_reproduced=[]),
        )
    report = next(iter(store.reports.values()))
    assert report.reproduced == [experiment.id]
    assert report.not_reproduced == []
    assert report.summary == "Reproduction completed: 1 of 1 experiment(s) reproduced."


@pytest.mark.anyio
async def test_idempotent_never_creates_a_second_report(store: Store) -> None:
    project = _project(store, status="completed")
    store.reports[uuid4()] = Report(project_id=project.id, summary="first")  # type: ignore[arg-type]
    async with db.get_session_factory()() as session:
        p = await session.get(Project, project.id)
        await persist_report(p, session, verdict=ReportVerdict())  # type: ignore[arg-type]
    # Still exactly the one pre-existing Report; the guard returned early.
    assert len(store.reports) == 1
    assert next(iter(store.reports.values())).summary == "first"


@pytest.mark.anyio
async def test_fallback_classifies_reproduced_not_reproduced_and_skips_missing_variant(
    store: Store,
) -> None:
    project = _project(store, status="rejected")
    project.rejection_reason = "needs a GPU"
    # One experiment reproduces (baseline == fixed), one does not (far off), one
    # has only a baseline run (no fixed) so it is omitted from both lists.
    reproduced_exp = _experiment(store, project)
    _run(store, reproduced_exp, "baseline", {"accuracy": 0.90})
    _run(store, reproduced_exp, "fixed", {"accuracy": 0.90})
    missed_exp = Experiment(project_id=project.id, name="missed", number=2)
    store.experiments[missed_exp.id] = missed_exp
    _run(store, missed_exp, "baseline", {"accuracy": 0.90})
    _run(store, missed_exp, "fixed", {"accuracy": 0.10})
    only_baseline = Experiment(project_id=project.id, name="partial", number=3)
    store.experiments[only_baseline.id] = only_baseline
    _run(store, only_baseline, "baseline", {"accuracy": 0.90})

    async with db.get_session_factory()() as session:
        p = await session.get(Project, project.id)
        await persist_report(p, session)  # type: ignore[arg-type]

    report = next(iter(store.reports.values()))
    assert report.reproduced == [reproduced_exp.id]
    assert report.not_reproduced == [missed_exp.id]
    # The resource rejection carries the reason and a rejection summary.
    assert report.rejected_for_resources is True
    assert report.rejection_reason == "needs a GPU"
    assert report.summary == "Project rejected for resources: needs a GPU"


@pytest.mark.anyio
async def test_failed_project_summary_branch(store: Store) -> None:
    # A ``failed`` Project (not completed, not rejected) with no runs: both lists
    # empty and the generic ``Project failed: ...`` summary branch is taken.
    project = _project(store, status="failed")
    async with db.get_session_factory()() as session:
        p = await session.get(Project, project.id)
        await persist_report(p, session)  # type: ignore[arg-type]
    report = next(iter(store.reports.values()))
    assert report.reproduced == []
    assert report.not_reproduced == []
    assert report.rejected_for_resources is False
    assert report.summary == "Project failed: 0 of 0 experiment(s) reproduced."


@pytest.mark.anyio
async def test_rejected_summary_defaults_reason_when_absent(store: Store) -> None:
    # A rejected Project without a rejection_reason falls back to the default.
    project = _project(store, status="rejected")
    async with db.get_session_factory()() as session:
        p = await session.get(Project, project.id)
        await persist_report(p, session)  # type: ignore[arg-type]
    report = next(iter(store.reports.values()))
    assert report.summary == "Project rejected for resources: insufficient compute resources"
