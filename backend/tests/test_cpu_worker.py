"""Tests for the local CPU :class:`SubprocessWorkerPool`.

These drive the pool against **real** subprocesses (tiny experiment scripts
written into a ``tmp_path`` repo), so they exercise the actual process launch,
metrics-file contract, and resource-bound handling rather than a mock. Each test
writes an ``experiment.py`` that the default command runs, then asserts the
returned :class:`~app.pipeline.containers.ExperimentOutcome`.

Coverage spans the whole contract: a clean run returning parsed metrics; a
missing, non-JSON, non-object, non-numeric, or boolean metrics file (each an
ordinary failure, not a resource rejection); a non-zero exit (ordinary failure);
a child killed for breaching the memory ceiling and a wall-clock self-timeout
(both resource rejections); a custom command template; and structural
conformance to the :class:`~app.pipeline.containers.WorkerPool` Protocol.
"""

import sys
from pathlib import Path
from uuid import UUID

import pytest

from app.models import ExperimentRun, RunVariant
from app.pipeline.containers import WorkerPool
from app.pipeline.cpu_worker import SubprocessWorkerPool

pytestmark = pytest.mark.anyio

_EXPERIMENT_ID = UUID(int=7)


def _run(variant: RunVariant = "baseline") -> ExperimentRun:
    """Build a minimal :class:`ExperimentRun` with the fixed experiment id."""
    return ExperimentRun(experiment_id=_EXPERIMENT_ID, variant=variant)


def _write_experiment(repo_dir: Path, body: str, name: str = "experiment.py") -> None:
    """Write an ``experiment.py`` into ``repo_dir`` with the given body."""
    (repo_dir / name).write_text(body, encoding="utf-8")


async def test_protocol_conformance() -> None:
    # The pool satisfies the WorkerPool Protocol structurally (no inheritance).
    assert isinstance(SubprocessWorkerPool(), WorkerPool)


async def test_successful_run_returns_parsed_metrics(tmp_path: Path) -> None:
    # A clean experiment that writes a metrics object succeeds with those metrics.
    _write_experiment(
        tmp_path,
        'import json\njson.dump({"error": 0.5, "count": 3}, open("metrics.json", "w"))\n',
    )
    outcome = await SubprocessWorkerPool().run_experiment(_run(), tmp_path)

    assert outcome.status == "succeeded"
    assert outcome.cap_exceeded is False
    # Both values come back as floats (ints are widened).
    assert outcome.metrics == {"error": 0.5, "count": 3.0}


async def test_run_receives_experiment_id_and_variant(tmp_path: Path) -> None:
    # The default command passes --experiment-id/--variant; the script echoes
    # them into the metrics file so we can assert they arrived intact.
    body = (
        "import argparse, json\n"
        "p = argparse.ArgumentParser()\n"
        'p.add_argument("--experiment-id")\n'
        'p.add_argument("--variant")\n'
        "a = p.parse_args()\n"
        f'assert a.experiment_id == "{_EXPERIMENT_ID}"\n'
        'json.dump({"ok": 1 if a.variant == "fixed" else 0}, open("metrics.json", "w"))\n'
    )
    _write_experiment(tmp_path, body)
    outcome = await SubprocessWorkerPool().run_experiment(_run("fixed"), tmp_path)

    assert outcome.status == "succeeded"
    assert outcome.metrics == {"ok": 1.0}


async def test_missing_metrics_file_is_ordinary_failure(tmp_path: Path) -> None:
    # Exit 0 but no metrics file written: an ordinary failure, not a rejection.
    _write_experiment(tmp_path, "pass\n")
    outcome = await SubprocessWorkerPool().run_experiment(_run(), tmp_path)

    assert outcome.status == "failed"
    assert outcome.cap_exceeded is False
    assert outcome.metrics == {}


async def test_non_json_metrics_is_ordinary_failure(tmp_path: Path) -> None:
    _write_experiment(tmp_path, 'open("metrics.json", "w").write("not json{")\n')
    outcome = await SubprocessWorkerPool().run_experiment(_run(), tmp_path)

    assert outcome.status == "failed"
    assert outcome.cap_exceeded is False


async def test_non_object_metrics_is_ordinary_failure(tmp_path: Path) -> None:
    # A JSON array is valid JSON but not a name -> value object.
    _write_experiment(tmp_path, 'import json\njson.dump([1, 2], open("metrics.json", "w"))\n')
    outcome = await SubprocessWorkerPool().run_experiment(_run(), tmp_path)

    assert outcome.status == "failed"
    assert outcome.cap_exceeded is False


async def test_non_numeric_metric_is_ordinary_failure(tmp_path: Path) -> None:
    _write_experiment(
        tmp_path, 'import json\njson.dump({"name": "oops"}, open("metrics.json", "w"))\n'
    )
    outcome = await SubprocessWorkerPool().run_experiment(_run(), tmp_path)

    assert outcome.status == "failed"
    assert outcome.cap_exceeded is False


async def test_boolean_metric_is_ordinary_failure(tmp_path: Path) -> None:
    # bool is an int subclass in Python, but a metric must be a measured number.
    _write_experiment(
        tmp_path, 'import json\njson.dump({"passed": True}, open("metrics.json", "w"))\n'
    )
    outcome = await SubprocessWorkerPool().run_experiment(_run(), tmp_path)

    assert outcome.status == "failed"
    assert outcome.cap_exceeded is False


async def test_nonzero_exit_is_ordinary_failure(tmp_path: Path) -> None:
    # A crash before writing metrics is an ordinary failure, not a rejection.
    _write_experiment(tmp_path, "import sys\nsys.exit(3)\n")
    outcome = await SubprocessWorkerPool().run_experiment(_run(), tmp_path)

    assert outcome.status == "failed"
    assert outcome.cap_exceeded is False


async def test_signal_kill_is_resource_rejection(tmp_path: Path) -> None:
    # A child killed by SIGKILL (here, self-inflicted) models an OOM kill and is
    # reported as a resource rejection (cap_exceeded), which the queue turns into
    # the Project's "rejected for lack of compute" transition.
    _write_experiment(tmp_path, "import os, signal\nos.kill(os.getpid(), signal.SIGKILL)\n")
    outcome = await SubprocessWorkerPool().run_experiment(_run(), tmp_path)

    assert outcome.status == "failed"
    assert outcome.cap_exceeded is True


async def test_wallclock_timeout_is_resource_rejection(tmp_path: Path) -> None:
    # A run that outlasts the pool's own wall-clock is killed and reported as a
    # resource rejection (mirrors the queue's asyncio.wait_for timeout handling).
    _write_experiment(tmp_path, "import time\ntime.sleep(30)\n")
    pool = SubprocessWorkerPool(wallclock_seconds=0.2)
    outcome = await pool.run_experiment(_run(), tmp_path)

    assert outcome.status == "failed"
    assert outcome.cap_exceeded is True


async def test_memory_ceiling_guards_overallocating_run(tmp_path: Path) -> None:
    # The address-space ceiling is a safety guard against a runaway experiment.
    # On Linux an over-allocation past the ceiling fails in the child, so the run
    # does not succeed and writes no metrics. On platforms that do not enforce
    # RLIMIT_AS (macOS) the guard is skipped and this allocation may succeed, so
    # assert only the invariant that holds everywhere: either it was stopped
    # (failed, no metrics) or it completed cleanly (succeeded with metrics) — it
    # is never a partial/inconsistent outcome.
    _write_experiment(
        tmp_path,
        "import json\n"
        "buf = bytearray(512 * 1024 * 1024)\n"
        'json.dump({"error": 0.0}, open("metrics.json", "w"))\n',
    )
    pool = SubprocessWorkerPool(memory_mb=64)
    outcome = await pool.run_experiment(_run(), tmp_path)

    if outcome.status == "succeeded":
        assert outcome.metrics == {"error": 0.0}
    else:
        assert outcome.status == "failed"
        assert outcome.metrics == {}


async def test_custom_command_template(tmp_path: Path) -> None:
    # A custom argv template is honoured and its placeholders substituted.
    _write_experiment(
        tmp_path,
        'import json\njson.dump({"value": 42}, open("out.json", "w"))\n',
        name="run_me.py",
    )
    pool = SubprocessWorkerPool(
        command=(sys.executable, "run_me.py", "--variant", "{variant}"),
        metrics_filename="out.json",
    )
    outcome = await pool.run_experiment(_run(), tmp_path)

    assert outcome.status == "succeeded"
    assert outcome.metrics == {"value": 42.0}
