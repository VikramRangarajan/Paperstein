"""Unit test for the pipeline-launch seam.

The route tests substitute :func:`app.pipeline.launch.launch_pipeline` to assert
it is invoked on a successful submission; this test exercises the real seam body
directly so the background-task scheduling is covered. The seam schedules
:func:`app.pipeline.orchestrator.run_pipeline` as an :mod:`asyncio` task and
returns immediately, retaining a strong reference so the task is not
garbage-collected before it runs.
"""

import asyncio
import logging
from uuid import UUID, uuid4

import pytest

from app.pipeline import launch


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.mark.anyio
async def test_launch_pipeline_schedules_run_pipeline(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[UUID, UUID]] = []

    async def _fake_run_pipeline(project_id: UUID, started_by_user_id: UUID) -> None:
        calls.append((project_id, started_by_user_id))

    monkeypatch.setattr(launch, "run_pipeline", _fake_run_pipeline)

    project_id = uuid4()
    user_id = uuid4()
    # Returns immediately (does not block on the pipeline) and schedules the task.
    assert launch.launch_pipeline(project_id, user_id) is None
    assert len(launch._tasks) == 1

    # Let the scheduled task run; it records its args and removes itself.
    task = next(iter(launch._tasks))
    await task

    assert calls == [(project_id, user_id)]
    assert launch._tasks == set()


@pytest.mark.anyio
async def test_launch_pipeline_logs_task_exception(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    async def _raising_run_pipeline(project_id: UUID, started_by_user_id: UUID) -> None:
        raise RuntimeError("boom")

    monkeypatch.setattr(launch, "run_pipeline", _raising_run_pipeline)

    project_id = uuid4()
    user_id = uuid4()
    with caplog.at_level(logging.ERROR, logger=launch.logger.name):
        launch.launch_pipeline(project_id, user_id)
        assert len(launch._tasks) == 1

        # Drive the loop until the scheduled task finishes (the done-callback
        # then discards it and logs the exception).
        task = next(iter(launch._tasks))
        with pytest.raises(RuntimeError):
            await task
        # Yield once so the done-callback runs.
        await asyncio.sleep(0)

    # The exception was logged (not lost to a "never retrieved" warning) and the
    # task was discarded from the strong-ref set.
    assert launch._tasks == set()
    records = [r for r in caplog.records if r.levelno == logging.ERROR]
    assert len(records) == 1
    assert str(project_id) in records[0].getMessage()
    assert records[0].exc_info is not None
    assert isinstance(records[0].exc_info[1], RuntimeError)


@pytest.mark.anyio
async def test_launch_pipeline_cancelled_task_is_not_logged(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    started = asyncio.Event()

    async def _long_run_pipeline(project_id: UUID, started_by_user_id: UUID) -> None:
        started.set()
        await asyncio.sleep(3600)

    monkeypatch.setattr(launch, "run_pipeline", _long_run_pipeline)

    project_id = uuid4()
    user_id = uuid4()
    with caplog.at_level(logging.ERROR, logger=launch.logger.name):
        launch.launch_pipeline(project_id, user_id)
        task = next(iter(launch._tasks))
        await started.wait()

        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        # Yield once so the done-callback runs.
        await asyncio.sleep(0)

    # Cancellation is not an error: nothing logged, and the task is discarded.
    assert launch._tasks == set()
    assert [r for r in caplog.records if r.levelno == logging.ERROR] == []
