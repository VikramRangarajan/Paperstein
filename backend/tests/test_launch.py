"""Unit test for the pipeline-launch seam.

The route tests substitute :func:`app.pipeline.launch.launch_pipeline` to assert
it is invoked on a successful submission; this test exercises the real seam body
directly so the background-task scheduling is covered. The seam schedules
:func:`app.pipeline.orchestrator.run_pipeline` as an :mod:`asyncio` task and
returns immediately, retaining a strong reference so the task is not
garbage-collected before it runs.
"""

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
