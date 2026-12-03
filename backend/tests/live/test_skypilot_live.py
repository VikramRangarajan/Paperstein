"""Opt-in smoke tests against a real SkyPilot cluster (e.g. Slurm on Scholar).

Excluded from the default run by ``-m 'not live'``. Run with::

    PAPERSTEIN_LIVE_INFRA=slurm/scholar \\
        uv run pytest -m live --no-cov tests/live/test_skypilot_live.py
"""

from __future__ import annotations

import os
from pathlib import Path
from uuid import uuid4

import pytest

from app.models import ExperimentRun, RunSpec
from app.pipeline.cpu_worker import ResourceEnvelope
from app.pipeline.skypilot_worker import SkyPilotConfig, SkyPilotWorkerPool

INFRA = os.environ.get("PAPERSTEIN_LIVE_INFRA")

pytestmark = [
    pytest.mark.live,
    pytest.mark.skipif(not INFRA, reason="set PAPERSTEIN_LIVE_INFRA (e.g. slurm/scholar)"),
]


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


def _build(
    tmp_path: Path, spec: RunSpec, wallclock_seconds: int
) -> tuple[SkyPilotWorkerPool, ExperimentRun]:
    (tmp_path / "hello.txt").write_text("hello\n")
    run = ExperimentRun(
        experiment_id=uuid4(), variant="baseline", status="queued", run_spec=spec.model_dump()
    )
    pool = SkyPilotWorkerPool(
        envelope=ResourceEnvelope(cpus=1, memory_mb=2048, wallclock_seconds=wallclock_seconds),
        config=SkyPilotConfig(
            cluster_name="pslive",
            infra=INFRA,
            accelerator=os.environ.get("PAPERSTEIN_LIVE_ACCELERATOR") or None,
        ),
    )
    return pool, run


@pytest.mark.anyio
async def test_live_run_succeeds_and_returns_metrics(tmp_path: Path) -> None:
    spec = RunSpec(
        setup=["uv python install 3.14", "uv venv --python 3.14 .venv"],
        run=[
            '.venv/bin/python -c "import sys; assert sys.version_info >= (3, 14)"',
            "echo '{\"accuracy\": 0.5}' > metrics.json",
        ],
        metrics_path="metrics.json",
    )
    pool, run = _build(tmp_path, spec, 600)
    outcome = await pool.run_experiment(run, tmp_path)
    assert outcome.status == "succeeded", outcome
    assert outcome.metrics == {"accuracy": 0.5}


@pytest.mark.anyio
async def test_live_wallclock_overrun_is_resource_rejection(tmp_path: Path) -> None:
    spec = RunSpec(setup=[], run=["sleep 600"], metrics_path="metrics.json")
    pool, run = _build(tmp_path, spec, 60)
    outcome = await pool.run_experiment(run, tmp_path)
    assert outcome.status == "failed", outcome
    assert outcome.cap_exceeded is True
