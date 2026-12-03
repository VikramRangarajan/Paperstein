"""Tests for startup recovery of work a previous backend process left in flight."""

from __future__ import annotations

import logging
from uuid import uuid4

import pytest

from app import db
from app import main as main_module
from app.models import Experiment, ExperimentRun, Paper, Project
from app.pipeline.recovery import (
    INTERRUPTED_MESSAGE,
    PIPELINE_STARTED_KEY,
    recover_interrupted_work,
)
from tests.e2e_support import FakeSessionFactory, Store


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


def _project(store: Store, status: str, *, launched: bool = True) -> Project:
    paper = Paper(source_ref="arxiv:1234.5678")
    project = Project(
        name=status,
        team_id=uuid4(),
        paper_id=paper.id,
        created_by_user_id=uuid4(),
        status=status,  # type: ignore[arg-type]
        project_metadata={PIPELINE_STARTED_KEY: "2026-01-01T00:00:00+00:00"} if launched else {},
    )
    store.papers[paper.id] = paper
    store.projects[project.id] = project
    return project


def _run(store: Store, project: Project, status: str) -> ExperimentRun:
    experiment = Experiment(project_id=project.id, name="e", number=1)
    store.experiments[experiment.id] = experiment
    run = ExperimentRun(
        experiment_id=experiment.id,
        variant="fixed",
        status=status,  # type: ignore[arg-type]
    )
    store.runs[run.id] = run
    return run


@pytest.mark.anyio
async def test_recovery_fails_in_flight_work_and_leaves_other_work_alone() -> None:
    store = Store()
    running = _project(store, "running")
    completed = _project(store, "completed")
    # Rows written directly (the dev seed) have no pipeline stamp: left alone.
    seeded_running = _project(store, "running", launched=False)
    seeded_submitted = _project(store, "submitted", launched=False)
    queued_run = _run(store, running, "queued")
    running_run = _run(store, running, "running")
    succeeded_run = _run(store, completed, "succeeded")

    async with FakeSessionFactory(store)() as session:
        counts = await recover_interrupted_work(session)  # type: ignore[arg-type]

    assert counts == (2, 1)
    assert store.projects[running.id].status == "failed"
    assert store.projects[running.id].error_message == INTERRUPTED_MESSAGE
    for untouched, status in (
        (completed, "completed"),
        (seeded_running, "running"),
        (seeded_submitted, "submitted"),
    ):
        assert store.projects[untouched.id].status == status
        assert store.projects[untouched.id].error_message is None
    for run in (queued_run, running_run):
        assert store.runs[run.id].status == "failed"
        assert store.runs[run.id].finished_at is not None
    assert store.runs[succeeded_run.id].status == "succeeded"


@pytest.mark.anyio
async def test_recovery_is_a_noop_when_nothing_is_in_flight() -> None:
    store = Store()
    _project(store, "completed")
    async with FakeSessionFactory(store)() as session:
        assert await recover_interrupted_work(session) == (0, 0)  # type: ignore[arg-type]


@pytest.mark.anyio
async def test_startup_recovery_logs_what_it_failed(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    store = Store()
    _run(store, _project(store, "running"), "running")
    monkeypatch.setattr(db, "get_session_factory", lambda: FakeSessionFactory(store))

    with caplog.at_level(logging.WARNING, logger="app.main"):
        await main_module._recover_interrupted_work()

    assert "failed 1 experiment run(s) and 1 project(s)" in caplog.text


@pytest.mark.anyio
async def test_startup_recovery_is_quiet_when_nothing_was_in_flight(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(db, "get_session_factory", lambda: FakeSessionFactory(Store()))

    with caplog.at_level(logging.WARNING, logger="app.main"):
        await main_module._recover_interrupted_work()

    assert caplog.text == ""
