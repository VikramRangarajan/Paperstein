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

The run-spec contract is exercised too: a run carrying a
:class:`~app.models.RunSpec` runs its ``setup`` then ``run`` shell lines in
``repo_dir``, writes all stdout+stderr to a per-run log FILE, reads metrics from
the spec's ``metrics_path``, and returns the log path plus a short ``log_tail``;
a failing ``setup`` or ``run`` line is an ordinary failure; and the server-owned
:class:`~app.pipeline.cpu_worker.ResourceEnvelope` drives the pool's bounds while
the legacy ``wallclock_seconds=``/``memory_mb=`` kwargs keep working.
"""

import sys
from pathlib import Path
from uuid import UUID

import pytest

from app.models import ExperimentRun, RunSpec, RunVariant
from app.pipeline.containers import WorkerPool
from app.pipeline.cpu_worker import (
    DEFAULT_MEMORY_MB,
    DEFAULT_WALLCLOCK_SECONDS,
    ResourceEnvelope,
    SubprocessWorkerPool,
)

pytestmark = pytest.mark.anyio

_EXPERIMENT_ID = UUID(int=7)


def _run(variant: RunVariant = "baseline", *, run_spec: RunSpec | None = None) -> ExperimentRun:
    """Build a minimal :class:`ExperimentRun` with the fixed experiment id.

    When ``run_spec`` is given it is serialized onto the run's ``run_spec``
    column exactly as the enqueue path does, so the pool takes the run-spec
    execution branch.
    """
    return ExperimentRun(
        experiment_id=_EXPERIMENT_ID,
        variant=variant,
        run_spec=run_spec.model_dump() if run_spec is not None else None,
    )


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


# --- Default path writes a per-run log file ---------------------------------


async def test_default_path_writes_log_file_and_tail(tmp_path: Path) -> None:
    # The default (no-run-spec) path captures stdout+stderr into a log FILE and
    # returns its path plus a short tail, without changing its outcome.
    _write_experiment(
        tmp_path,
        "import sys, json\n"
        'print("default stdout marker")\n'
        'print("default stderr marker", file=sys.stderr)\n'
        'json.dump({"error": 0.5}, open("metrics.json", "w"))\n',
    )
    outcome = await SubprocessWorkerPool().run_experiment(_run(), tmp_path)

    assert outcome.status == "succeeded"
    assert outcome.metrics == {"error": 0.5}
    # artifact_ref points at an existing log file holding both streams.
    assert outcome.artifact_ref is not None
    log_path = Path(outcome.artifact_ref)
    assert log_path.is_file()
    log_text = log_path.read_text(encoding="utf-8")
    assert "default stdout marker" in log_text
    assert "default stderr marker" in log_text
    assert outcome.log_tail is not None
    assert "default stdout marker" in outcome.log_tail


# --- ResourceEnvelope wiring ------------------------------------------------


def test_resource_envelope_defaults() -> None:
    # The CPU-dev envelope defaults are a small, server-owned compute policy.
    envelope = ResourceEnvelope()
    assert envelope.cpus == 1
    assert envelope.memory_mb == DEFAULT_MEMORY_MB
    assert envelope.wallclock_seconds == DEFAULT_WALLCLOCK_SECONDS


def test_pool_derives_bounds_from_envelope() -> None:
    # A custom envelope drives the pool's wall-clock and memory bounds.
    envelope = ResourceEnvelope(cpus=4, memory_mb=256, wallclock_seconds=12.5)
    pool = SubprocessWorkerPool(envelope=envelope)
    assert pool.wallclock_seconds == 12.5
    assert pool.memory_mb == 256
    assert pool.envelope.cpus == 4


def test_legacy_kwargs_override_envelope_fields() -> None:
    # The legacy wallclock_seconds=/memory_mb= kwargs still work and override the
    # matching envelope fields, so existing callers keep constructing the pool.
    pool = SubprocessWorkerPool(wallclock_seconds=0.5, memory_mb=128)
    assert pool.wallclock_seconds == 0.5
    assert pool.memory_mb == 128
    # Unspecified envelope fields keep their defaults.
    assert pool.envelope.cpus == 1


# --- Run-spec execution path ------------------------------------------------


async def test_run_spec_runs_setup_then_run_and_reads_metrics(tmp_path: Path) -> None:
    # A run carrying a RunSpec runs setup then run (shell lines) in repo_dir,
    # writes metrics to the spec's metrics_path, and returns them with a log ref.
    spec = RunSpec(
        setup=["echo preparing-env", "mkdir -p results"],
        run=[
            "echo running-experiment",
            f"{sys.executable} -c "
            '\'import json; json.dump({"score": 0.75}, open("results/metrics.json", "w"))\'',
        ],
        metrics_path="results/metrics.json",
    )
    outcome = await SubprocessWorkerPool().run_experiment(_run(run_spec=spec), tmp_path)

    assert outcome.status == "succeeded"
    assert outcome.cap_exceeded is False
    assert outcome.metrics == {"score": 0.75}
    # The log file exists and accumulates all setup+run stdout (grep-able).
    assert outcome.artifact_ref is not None
    log_path = Path(outcome.artifact_ref)
    assert log_path.is_file()
    log_text = log_path.read_text(encoding="utf-8")
    assert "preparing-env" in log_text
    assert "running-experiment" in log_text
    assert outcome.log_tail is not None
    assert "running-experiment" in outcome.log_tail


async def test_run_spec_captures_stdout_and_stderr(tmp_path: Path) -> None:
    # Both stdout and stderr from the commands land in the single per-run log.
    spec = RunSpec(
        setup=["echo to-stdout", "echo to-stderr 1>&2"],
        run=[f'{sys.executable} -c \'import json; json.dump({{"ok": 1}}, open("m.json", "w"))\''],
        metrics_path="m.json",
    )
    outcome = await SubprocessWorkerPool().run_experiment(_run(run_spec=spec), tmp_path)

    assert outcome.status == "succeeded"
    assert outcome.artifact_ref is not None
    log_text = Path(outcome.artifact_ref).read_text(encoding="utf-8")
    assert "to-stdout" in log_text
    assert "to-stderr" in log_text


async def test_run_spec_failing_setup_is_ordinary_failure(tmp_path: Path) -> None:
    # A non-zero setup command stops the sequence and is an ordinary failure
    # (not a resource rejection); the run command never executes.
    spec = RunSpec(
        setup=["echo before-failure", "exit 2"],
        run=[f'{sys.executable} -c \'open("ran", "w").write("x")\''],
        metrics_path="m.json",
    )
    outcome = await SubprocessWorkerPool().run_experiment(_run(run_spec=spec), tmp_path)

    assert outcome.status == "failed"
    assert outcome.cap_exceeded is False
    assert outcome.metrics == {}
    # The run command did not execute because setup failed first.
    assert not (tmp_path / "ran").exists()
    # The failure is still logged for grepping.
    assert outcome.artifact_ref is not None
    assert "before-failure" in Path(outcome.artifact_ref).read_text(encoding="utf-8")


async def test_run_spec_failing_run_is_ordinary_failure(tmp_path: Path) -> None:
    # A non-zero run command (after setup succeeds) is an ordinary failure.
    spec = RunSpec(
        setup=["echo setup-ok"],
        run=["echo about-to-fail", "exit 7"],
        metrics_path="m.json",
    )
    outcome = await SubprocessWorkerPool().run_experiment(_run(run_spec=spec), tmp_path)

    assert outcome.status == "failed"
    assert outcome.cap_exceeded is False
    assert outcome.metrics == {}
    log_text = Path(str(outcome.artifact_ref)).read_text(encoding="utf-8")
    assert "setup-ok" in log_text
    assert "about-to-fail" in log_text


async def test_run_spec_missing_metrics_is_ordinary_failure(tmp_path: Path) -> None:
    # Commands succeed but the metrics file at metrics_path is never written.
    spec = RunSpec(setup=[], run=["echo done"], metrics_path="results/metrics.json")
    outcome = await SubprocessWorkerPool().run_experiment(_run(run_spec=spec), tmp_path)

    assert outcome.status == "failed"
    assert outcome.cap_exceeded is False
    assert outcome.metrics == {}


async def test_run_spec_wallclock_timeout_is_resource_rejection(tmp_path: Path) -> None:
    # A run-spec command that outlasts the pool's wall-clock is killed and
    # reported as a resource rejection (cap_exceeded), like the default path.
    spec = RunSpec(setup=[], run=["sleep 30"], metrics_path="m.json")
    pool = SubprocessWorkerPool(wallclock_seconds=0.2)
    outcome = await pool.run_experiment(_run(run_spec=spec), tmp_path)

    assert outcome.status == "failed"
    assert outcome.cap_exceeded is True


# --- ResourceEnvelope.from_env ------------------------------------------------


def test_envelope_from_env_unset_and_empty_use_defaults() -> None:
    assert ResourceEnvelope.from_env({}) == ResourceEnvelope()
    empty = {
        "PAPERSTEIN_RUN_CPUS": "",
        "PAPERSTEIN_RUN_MEMORY_MB": "  ",
        "PAPERSTEIN_RUN_WALLCLOCK_SECONDS": "",
    }
    assert ResourceEnvelope.from_env(empty) == ResourceEnvelope()


def test_envelope_from_env_reads_values() -> None:
    env = {
        "PAPERSTEIN_RUN_CPUS": "4",
        "PAPERSTEIN_RUN_MEMORY_MB": "16384",
        "PAPERSTEIN_RUN_WALLCLOCK_SECONDS": "7200",
    }
    assert ResourceEnvelope.from_env(env) == ResourceEnvelope(
        cpus=4, memory_mb=16384, wallclock_seconds=7200
    )


def test_envelope_from_env_defaults_to_process_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PAPERSTEIN_RUN_CPUS", "3")
    assert ResourceEnvelope.from_env().cpus == 3


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("PAPERSTEIN_RUN_CPUS", "abc"),
        ("PAPERSTEIN_RUN_CPUS", "1.5"),
        ("PAPERSTEIN_RUN_CPUS", "0"),
        ("PAPERSTEIN_RUN_MEMORY_MB", "-1"),
        ("PAPERSTEIN_RUN_WALLCLOCK_SECONDS", "nan"),
        ("PAPERSTEIN_RUN_WALLCLOCK_SECONDS", "inf"),
        ("PAPERSTEIN_RUN_WALLCLOCK_SECONDS", "0"),
        ("PAPERSTEIN_RUN_WALLCLOCK_SECONDS", "soon"),
    ],
)
def test_envelope_from_env_rejects_invalid(name: str, value: str) -> None:
    with pytest.raises(ValueError, match=name):
        ResourceEnvelope.from_env({name: value})
