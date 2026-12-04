"""Tests for the remote :class:`SkyPilotWorkerPool` — cluster-free.

The pool is driven entirely through a **fake** :class:`SkyClient` (the injectable
SDK boundary) returning canned job ids / states / downloaded directories, so the
whole orchestration is exercised without a SkyPilot cluster: the RunSpec/default
→ :class:`TaskSpec` translation, the :class:`ResourceEnvelope` →
``sky.Resources`` mapping (asserted by injecting a fake ``sky`` module and
reading back the recorded constructor args), the terminal-state →
:class:`~app.pipeline.containers.ExperimentOutcome` mapping (SUCCEEDED / TIMEOUT
/ OOM / FAILED → status + cap_exceeded), the synced-metrics parsing + log tail
(reusing the shared validator), the poll-until-terminal loop, the
``WORKER_BACKEND`` selector in :mod:`app.main`, and structural conformance to the
:class:`~app.pipeline.containers.WorkerPool` Protocol. The only lines not covered
here are the real-SDK wiring inside ``_RealSkyClient`` (needs a cluster), which
carry a narrow ``# pragma: no cover``.
"""

from __future__ import annotations

import asyncio
import logging
import math
import re
import shlex
import subprocess
import sys
import types
from pathlib import Path
from uuid import UUID

import pytest

from app.models import ExperimentRun, RunSpec, RunVariant
from app.pipeline.containers import WorkerPool
from app.pipeline.cpu_worker import ResourceEnvelope
from app.pipeline.skypilot_worker import (
    _UV_BOOTSTRAP,
    DEFAULT_ACCELERATOR,
    DEFAULT_CLUSTER_NAME,
    HARD_WALLCLOCK_CAP_SECONDS,
    SkyClient,
    SkyPilotConfig,
    SkyPilotWorkerPool,
    TaskSpec,
    _extract_metrics_block,
    _find_log,
    _materialize_metrics,
    _timeout_wrapped,
    classify_terminal_state,
    ensure_skyignore,
    is_terminal_state,
    unique_cluster_name,
)

pytestmark = pytest.mark.anyio

_EXPERIMENT_ID = UUID(int=11)


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


def _run(variant: RunVariant = "baseline", *, run_spec: RunSpec | None = None) -> ExperimentRun:
    """Build a minimal :class:`ExperimentRun` with the fixed experiment id."""
    return ExperimentRun(
        experiment_id=_EXPERIMENT_ID,
        variant=variant,
        run_spec=run_spec.model_dump() if run_spec is not None else None,
    )


class FakeSkyClient:
    """A canned :class:`SkyClient` that drives the pool without a cluster.

    ``states`` is the sequence of statuses :meth:`job_status` returns on
    successive polls (the last is terminal). ``local_dir`` is the directory
    :meth:`download_logs` reports as the synced files location. Records the
    launched task and the calls made so a test can assert the orchestration.
    """

    def __init__(self, *, states: list[str], local_dir: Path) -> None:
        self._states = states
        self._local_dir = local_dir
        self.launched: object | None = None
        self.launch_cluster: str | None = None
        self.status_polls = 0
        self.downloaded_job: int | None = None
        self.cancelled: list[tuple[str, int]] = []
        self.downed: list[str] = []
        self.fail_on: set[str] = set()

    async def launch(self, task: object, cluster_name: str) -> int:
        self.launched = task
        self.launch_cluster = cluster_name
        if "launch" in self.fail_on:
            raise RuntimeError("launch boom")
        return 42

    async def job_status(self, cluster_name: str, job_id: int) -> str:
        state = self._states[min(self.status_polls, len(self._states) - 1)]
        self.status_polls += 1
        if "poll" in self.fail_on:
            raise RuntimeError("poll boom")
        if "hang" in self.fail_on:
            await asyncio.sleep(3600)
        return state

    async def download_logs(self, cluster_name: str, job_id: int) -> str:
        self.downloaded_job = job_id
        return str(self._local_dir)

    async def cancel(self, cluster_name: str, job_id: int) -> None:
        self.cancelled.append((cluster_name, job_id))
        if "cancel" in self.fail_on:
            raise RuntimeError("cancel boom")

    async def down(self, cluster_name: str) -> None:
        self.downed.append(cluster_name)
        if "down" in self.fail_on:
            raise RuntimeError("down boom")


def _write_remote_files(
    local_dir: Path, *, metrics: str | None = None, log: str = "line\n"
) -> None:
    """Write the files the fake 'download' brings back into ``local_dir``."""
    local_dir.mkdir(parents=True, exist_ok=True)
    if metrics is not None:
        log += f"PAPERSTEIN_METRICS_BEGIN\n{metrics}\nPAPERSTEIN_METRICS_END\n"
    (local_dir / "run.log").write_text(log, encoding="utf-8")


# --- Protocol conformance ---------------------------------------------------


def test_protocol_conformance() -> None:
    # The pool satisfies the WorkerPool Protocol structurally (no inheritance).
    assert isinstance(SkyPilotWorkerPool(client=_noop_client()), WorkerPool)


def _noop_client() -> SkyClient:
    """A minimal SkyClient standing in for the real one in pure construction."""
    return FakeSkyClient(states=["SUCCEEDED"], local_dir=Path("/tmp/x"))  # noqa: S108


# --- Config from env --------------------------------------------------------


def test_config_defaults_when_env_unset() -> None:
    config = SkyPilotConfig.from_env({})
    assert config.cluster_name == DEFAULT_CLUSTER_NAME
    assert config.accelerator is None
    assert DEFAULT_ACCELERATOR is None
    assert config.region is None
    assert config.infra is None


def test_config_reads_env_overrides() -> None:
    config = SkyPilotConfig.from_env(
        {
            "SKYPILOT_CLUSTER_NAME": "slurm-login",
            "SKYPILOT_ACCELERATOR": "A100:2",
            "SKYPILOT_REGION": "us-east",
            "SKYPILOT_INFRA": "slurm/scholar",
        }
    )
    assert config.infra == "slurm/scholar"
    assert config.cluster_name == "slurm-login"
    assert config.accelerator == "A100:2"
    assert config.region == "us-east"


def test_config_empty_accelerator_selects_none() -> None:
    # An explicitly empty accelerator env value means a CPU-only target.
    config = SkyPilotConfig.from_env({"SKYPILOT_ACCELERATOR": ""})
    assert config.accelerator is None


def test_config_empty_infra_is_none() -> None:
    assert SkyPilotConfig.from_env({"SKYPILOT_INFRA": ""}).infra is None


def test_config_from_process_env(monkeypatch: pytest.MonkeyPatch) -> None:
    # from_env() with no arg reads os.environ.
    monkeypatch.setenv("SKYPILOT_CLUSTER_NAME", "from-process")
    monkeypatch.delenv("SKYPILOT_ACCELERATOR", raising=False)
    monkeypatch.delenv("SKYPILOT_REGION", raising=False)
    config = SkyPilotConfig.from_env()
    assert config.cluster_name == "from-process"
    assert config.accelerator == DEFAULT_ACCELERATOR


# --- Terminal-state classification (pure) -----------------------------------


@pytest.mark.parametrize(
    ("state", "expected"),
    [
        ("SUCCEEDED", (True, False)),
        ("succeeded", (True, False)),
        ("TIMEOUT", (False, True)),
        ("OUT_OF_MEMORY", (False, True)),
        ("OOM", (False, True)),
        ("FAILED_NO_RESOURCE", (False, True)),
        ("FAILED", (False, False)),
        ("FAILED_SETUP", (False, False)),
        ("CANCELLED", (False, False)),
    ],
)
def test_classify_terminal_state(state: str, expected: tuple[bool, bool]) -> None:
    assert classify_terminal_state(state) == expected


@pytest.mark.parametrize(
    ("state", "terminal"),
    [
        ("SUCCEEDED", True),
        ("FAILED", True),
        ("TIMEOUT", True),
        ("OUT_OF_MEMORY", True),
        ("CANCELLED", True),
        ("RUNNING", False),
        ("PENDING", False),
        ("SETTING_UP", False),
        ("", False),
    ],
)
def test_is_terminal_state(state: str, terminal: bool) -> None:
    assert is_terminal_state(state) is terminal


# --- RunSpec / default -> TaskSpec translation ------------------------------


def test_build_task_spec_from_run_spec(tmp_path: Path) -> None:
    spec = RunSpec(
        setup=["pip install -r requirements.txt"],
        run=["python train.py", "python eval.py"],
        metrics_path="results/metrics.json",
    )
    pool = SkyPilotWorkerPool(client=_noop_client())
    task_spec = pool._build_task_spec(_run(run_spec=spec), tmp_path)

    assert task_spec.setup == ["pip install -r requirements.txt"]
    assert task_spec.run == ["python train.py", "python eval.py"]
    assert task_spec.metrics_remote_path.endswith("results/metrics.json")
    assert task_spec.workdir == str(tmp_path)


def test_build_task_spec_default_contract(tmp_path: Path) -> None:
    # Without a run-spec, the default experiment command is the single run line.
    pool = SkyPilotWorkerPool(client=_noop_client())
    task_spec = pool._build_task_spec(_run("fixed"), tmp_path)

    assert task_spec.setup == []
    assert len(task_spec.run) == 1
    assert "experiment.py" in task_spec.run[0]
    assert str(_EXPERIMENT_ID) in task_spec.run[0]
    assert "--variant fixed" in task_spec.run[0]
    assert task_spec.metrics_remote_path.endswith("metrics.json")


def test_build_task_spec_maps_envelope_resources(tmp_path: Path) -> None:
    envelope = ResourceEnvelope(cpus=8, memory_mb=32768, wallclock_seconds=1800)
    config = SkyPilotConfig(cluster_name="c", accelerator="V100:1", region="eu")
    pool = SkyPilotWorkerPool(envelope=envelope, config=config, client=_noop_client())
    task_spec = pool._build_task_spec(_run(), tmp_path)

    assert task_spec.cpus == 8
    assert task_spec.memory_mb == 32768
    assert task_spec.accelerator == "V100:1"
    assert task_spec.region == "eu"
    assert task_spec.infra is None
    # Under the hard cap, the envelope's wall-clock passes through.
    assert task_spec.timeout_seconds == 1800


def test_build_task_spec_clamps_wallclock_to_hard_cap(tmp_path: Path) -> None:
    # An envelope asking for more than the 4h hard cap is clamped down.
    envelope = ResourceEnvelope(wallclock_seconds=HARD_WALLCLOCK_CAP_SECONDS * 3)
    pool = SkyPilotWorkerPool(envelope=envelope, client=_noop_client())
    task_spec = pool._build_task_spec(_run(), tmp_path)
    assert task_spec.timeout_seconds == HARD_WALLCLOCK_CAP_SECONDS


# --- TaskSpec -> sky.Task / sky.Resources (fake sky module) -----------------


class _FakeResources:
    """Records the ``sky.Resources(...)`` kwargs so the mapping is assertable."""

    def __init__(self, **kwargs: object) -> None:
        self.kwargs = kwargs


class _FakeTask:
    """Records the ``sky.Task(...)`` args and set_resources/file_mounts calls."""

    def __init__(self, name: str | None = None, setup: str | None = None, run: str | None = None):
        self.name = name
        self.setup = setup
        self.run = run
        self.resources: _FakeResources | None = None
        self.workdir: str | None = None
        self.file_mounts: dict[str, str] | None = None

    def set_resources(self, resources: _FakeResources) -> None:
        self.resources = resources

    def set_file_mounts(self, file_mounts: dict[str, str]) -> None:
        self.file_mounts = file_mounts


@pytest.fixture
def fake_sky(monkeypatch: pytest.MonkeyPatch) -> types.ModuleType:
    """Inject a fake ``sky`` module exposing Task/Resources for the translation."""
    module = types.ModuleType("sky")
    module.Resources = _FakeResources  # type: ignore[attr-defined]
    module.Task = _FakeTask  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "sky", module)
    return module


def test_to_sky_task_maps_resources_and_mounts(fake_sky: types.ModuleType, tmp_path: Path) -> None:
    envelope = ResourceEnvelope(cpus=4, memory_mb=8192)
    config = SkyPilotConfig(cluster_name="c", accelerator="A30:1", infra="slurm/scholar")
    pool = SkyPilotWorkerPool(envelope=envelope, config=config, client=_noop_client())
    spec = RunSpec(setup=["echo setup"], run=["echo go"], metrics_path="m.json")
    task_spec = pool._build_task_spec(_run(run_spec=spec), tmp_path)

    task = pool._to_sky_task(task_spec)
    assert isinstance(task, _FakeTask)
    assert task.setup == f"{_UV_BOOTSTRAP}\necho setup"
    # run executes the body under timeout (default envelope wall-clock), shell-quoted.
    expected_seconds = math.ceil(envelope.wallclock_seconds)
    assert task.run == (
        f"{_UV_BOOTSTRAP}\n"
        f"timeout -k 30 {expected_seconds} bash -c 'echo go'\n"
        "rc=$?\n"
        'if [ "$rc" -eq 124 ]; then echo PAPERSTEIN_TIMEOUT; fi\n'
        'if [ "$rc" -eq 0 ]; then\n'
        "  echo PAPERSTEIN_METRICS_BEGIN\n"
        "  cat m.json\n"
        "  echo\n"
        "  echo PAPERSTEIN_METRICS_END\n"
        "fi\n"
        'exit "$rc"'
    )
    # Resources carry cpus, memory in GB (MB/1024), accelerator, region.
    assert task.resources is not None
    assert task.resources.kwargs["cpus"] == 4
    assert task.resources.kwargs["memory"] == 8.0
    assert task.resources.kwargs["accelerators"] == "A30:1"
    assert task.resources.kwargs["infra"] == "slurm/scholar"
    assert task.resources.kwargs["region"] is None
    # The local repo is uploaded via workdir, not file_mounts.
    assert task.workdir == str(tmp_path)
    assert task.file_mounts is None


def test_to_sky_task_default_is_cpu_and_quotes_body(
    fake_sky: types.ModuleType, tmp_path: Path
) -> None:
    pool = SkyPilotWorkerPool(config=SkyPilotConfig(), client=_noop_client())
    spec = RunSpec(run=["echo 'it''s'", "python a.py"], metrics_path="m.json")
    task = pool._to_sky_task(pool._build_task_spec(_run(run_spec=spec), tmp_path))
    assert isinstance(task, _FakeTask)
    assert task.resources is not None
    assert task.resources.kwargs["accelerators"] is None
    assert task.resources.kwargs["infra"] is None
    body = "echo 'it''s'\npython a.py"
    assert f"bash -c {shlex.quote(body)}\n" in str(task.run)


def test_to_sky_task_no_setup_still_bootstraps_uv(
    fake_sky: types.ModuleType, tmp_path: Path
) -> None:
    # Even without setup lines the setup script installs uv on the node.
    pool = SkyPilotWorkerPool(client=_noop_client())
    task_spec = pool._build_task_spec(_run(), tmp_path)
    task = pool._to_sky_task(task_spec)
    assert isinstance(task, _FakeTask)
    assert str(task.setup).startswith(_UV_BOOTSTRAP)


# --- outcome construction from synced files ---------------------------------


def test_build_outcome_succeeded_parses_metrics(tmp_path: Path) -> None:
    _write_remote_files(tmp_path, metrics='{"accuracy": 0.9, "loss": 2}', log="training done\n")
    pool = SkyPilotWorkerPool(client=_noop_client())
    outcome = pool._build_outcome("SUCCEEDED", tmp_path, "metrics.json")

    assert outcome.status == "succeeded"
    assert outcome.cap_exceeded is False
    assert outcome.metrics == {"accuracy": 0.9, "loss": 2.0}
    assert outcome.artifact_ref == str(tmp_path / "run.log")
    assert outcome.log_tail is not None
    assert "training done" in outcome.log_tail


def test_build_outcome_succeeded_missing_metrics_is_ordinary_failure(tmp_path: Path) -> None:
    _write_remote_files(tmp_path, metrics=None)  # no metrics.json written
    pool = SkyPilotWorkerPool(client=_noop_client())
    outcome = pool._build_outcome("SUCCEEDED", tmp_path, "metrics.json")

    assert outcome.status == "failed"
    assert outcome.cap_exceeded is False
    assert outcome.metrics == {}


def test_build_outcome_succeeded_malformed_metrics_is_ordinary_failure(tmp_path: Path) -> None:
    _write_remote_files(tmp_path, metrics="not json{")
    pool = SkyPilotWorkerPool(client=_noop_client())
    outcome = pool._build_outcome("SUCCEEDED", tmp_path, "metrics.json")

    assert outcome.status == "failed"
    assert outcome.cap_exceeded is False


def test_build_outcome_timeout_is_resource_rejection(tmp_path: Path) -> None:
    _write_remote_files(tmp_path, metrics='{"x": 1}')
    pool = SkyPilotWorkerPool(client=_noop_client())
    outcome = pool._build_outcome("TIMEOUT", tmp_path, "metrics.json")

    assert outcome.status == "failed"
    assert outcome.cap_exceeded is True
    # A cap breach ignores any metrics and marks the resource rejection.
    assert outcome.metrics == {}


def test_build_outcome_timeout_sentinel_is_resource_rejection(tmp_path: Path) -> None:
    # `timeout` kills the workload, the job ends FAILED, the log carries the sentinel.
    _write_remote_files(tmp_path, log="training\nPAPERSTEIN_TIMEOUT\n")
    pool = SkyPilotWorkerPool(client=_noop_client())
    outcome = pool._build_outcome("FAILED", tmp_path, "metrics.json")
    assert outcome.status == "failed"
    assert outcome.cap_exceeded is True


def test_build_outcome_missing_log_is_ordinary_failure(tmp_path: Path) -> None:
    pool = SkyPilotWorkerPool(client=_noop_client())
    outcome = pool._build_outcome("FAILED", tmp_path, "metrics.json")
    assert outcome.cap_exceeded is False


def test_timeout_wrapper_exits_124_and_echoes_sentinel(tmp_path: Path) -> None:
    # Execute the real wrapper: a 1s limit around a sleep reports the sentinel and exit 124.
    script = _timeout_wrapped("sleep 5", 1)
    result = subprocess.run(  # noqa: S603
        ["bash", "-c", script], capture_output=True, text=True, check=False, cwd=tmp_path
    )
    assert result.returncode == 124
    assert result.stdout.splitlines() == ["PAPERSTEIN_TIMEOUT"]
    ok = subprocess.run(  # noqa: S603
        ["bash", "-c", _timeout_wrapped("echo hi; exit 3", 5)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert ok.returncode == 3
    assert ok.stdout == "hi\n"


def test_build_outcome_oom_is_resource_rejection(tmp_path: Path) -> None:
    _write_remote_files(tmp_path)
    pool = SkyPilotWorkerPool(client=_noop_client())
    outcome = pool._build_outcome("OUT_OF_MEMORY", tmp_path, "metrics.json")

    assert outcome.status == "failed"
    assert outcome.cap_exceeded is True


def test_build_outcome_failed_is_ordinary_failure(tmp_path: Path) -> None:
    _write_remote_files(tmp_path)
    pool = SkyPilotWorkerPool(client=_noop_client())
    outcome = pool._build_outcome("FAILED", tmp_path, "metrics.json")

    assert outcome.status == "failed"
    assert outcome.cap_exceeded is False


# --- end-to-end run_experiment through the fake client ----------------------


async def test_run_experiment_success(fake_sky: types.ModuleType, tmp_path: Path) -> None:
    remote = tmp_path / "synced"
    _write_remote_files(remote, metrics='{"score": 0.5}')
    client = FakeSkyClient(states=["PENDING", "RUNNING", "SUCCEEDED"], local_dir=remote)
    pool = SkyPilotWorkerPool(client=client, poll_interval=0)
    spec = RunSpec(setup=[], run=["python run.py"], metrics_path="metrics.json")

    outcome = await pool.run_experiment(_run(run_spec=spec), tmp_path)

    assert outcome.status == "succeeded"
    assert outcome.metrics == {"score": 0.5}
    # The pool launched on the configured cluster, polled past the non-terminal
    # states, and downloaded job 42's files.
    assert client.launch_cluster is not None
    assert client.launch_cluster.startswith(f"{DEFAULT_CLUSTER_NAME}-")
    assert client.status_polls == 3
    assert client.downloaded_job == 42


async def test_run_experiment_timeout_cap_exceeded(
    fake_sky: types.ModuleType, tmp_path: Path
) -> None:
    remote = tmp_path / "synced"
    _write_remote_files(remote)
    client = FakeSkyClient(states=["RUNNING", "TIMEOUT"], local_dir=remote)
    pool = SkyPilotWorkerPool(client=client, poll_interval=0)

    outcome = await pool.run_experiment(_run(), tmp_path)

    assert outcome.status == "failed"
    assert outcome.cap_exceeded is True


async def test_run_experiment_default_contract(fake_sky: types.ModuleType, tmp_path: Path) -> None:
    # A run with no run-spec uses the default experiment command and metrics.json.
    remote = tmp_path / "synced"
    _write_remote_files(remote, metrics='{"ok": 1}')
    client = FakeSkyClient(states=["SUCCEEDED"], local_dir=remote)
    pool = SkyPilotWorkerPool(client=client, poll_interval=0)

    outcome = await pool.run_experiment(_run("baseline"), tmp_path)

    assert outcome.status == "succeeded"
    assert outcome.metrics == {"ok": 1.0}
    assert isinstance(client.launched, _FakeTask)


# --- TaskSpec is a plain value model ----------------------------------------


def test_task_spec_is_a_value_model() -> None:
    spec = TaskSpec(
        setup=["a"],
        run=["b"],
        metrics_remote_path="/r/m.json",
        metrics_relpath="m.json",
        log_remote_path="/r/run.log",
        workdir="/local",
        cpus=1,
        memory_mb=1024,
        accelerator=None,
        region=None,
        infra=None,
        timeout_seconds=1.0,
    )
    assert spec.cpus == 1
    assert spec.accelerator is None


# --- uv bootstrap, metrics return path, lifecycle ---------------------------


def _fake_home(tmp_path: Path) -> dict[str, str]:
    """An env with a fake HOME holding a stub ``uv`` and no real one on PATH."""
    home = tmp_path / "home"
    (home / ".local" / "bin").mkdir(parents=True)
    uv = home / ".local" / "bin" / "uv"
    uv.write_text("#!/bin/sh\necho uv-stub\n")
    uv.chmod(0o755)
    return {"HOME": str(home), "PATH": "/usr/bin:/bin"}


def test_uv_bootstrap_puts_uv_on_path_and_skips_install(tmp_path: Path) -> None:
    result = subprocess.run(  # noqa: S603
        ["bash", "-c", f"{_UV_BOOTSTRAP}\nuv"],
        capture_output=True,
        text=True,
        check=False,
        env=_fake_home(tmp_path),
    )
    assert result.returncode == 0
    assert result.stdout == "uv-stub\n"


def test_run_script_prints_metrics_block_on_success(tmp_path: Path) -> None:
    (tmp_path / "out").mkdir()
    (tmp_path / "out" / "m.json").write_text('{"a": 1}')
    script = _timeout_wrapped("true", 5, "out/m.json")
    ok = subprocess.run(  # noqa: S603
        ["bash", "-c", script], capture_output=True, text=True, check=False, cwd=tmp_path
    )
    assert ok.returncode == 0
    assert ok.stdout == 'PAPERSTEIN_METRICS_BEGIN\n{"a": 1}\nPAPERSTEIN_METRICS_END\n'
    failed = subprocess.run(  # noqa: S603
        ["bash", "-c", _timeout_wrapped("exit 2", 5, "out/m.json")],
        capture_output=True,
        text=True,
        check=False,
        cwd=tmp_path,
    )
    assert failed.returncode == 2
    assert "PAPERSTEIN_METRICS" not in failed.stdout


def test_extract_metrics_block_variants(tmp_path: Path) -> None:
    log = tmp_path / "run.log"
    assert _extract_metrics_block(log) is None  # unreadable
    log.write_text("noise\nPAPERSTEIN_METRICS_END\nPAPERSTEIN_METRICS_BEGIN\n{}\n")
    assert _extract_metrics_block(log) is None  # END before BEGIN, never closed
    log.write_text(
        "PAPERSTEIN_METRICS_BEGIN\nold\nPAPERSTEIN_METRICS_END\n"
        'PAPERSTEIN_METRICS_BEGIN\n{"a":\nPAPERSTEIN_METRICS_END\n'
    )
    assert _extract_metrics_block(log) == '{"a":'


def test_find_log_prefers_top_level_then_nested(tmp_path: Path) -> None:
    assert _find_log(tmp_path) == tmp_path / "run.log"  # absent
    nested = tmp_path / "tasks"
    nested.mkdir()
    (nested / "run.log").write_text("x")
    assert _find_log(tmp_path) == nested / "run.log"
    (tmp_path / "run.log").write_text("y")
    assert _find_log(tmp_path) == tmp_path / "run.log"


def test_materialize_metrics_creates_parent_dirs(tmp_path: Path) -> None:
    _write_remote_files(tmp_path, metrics='{"a": 2}')
    dest = _materialize_metrics(tmp_path, "out/deep/m.json")
    assert dest == (tmp_path / "out" / "deep" / "m.json").resolve()
    assert dest is not None
    assert dest.read_text() == '{"a": 2}'


@pytest.mark.parametrize("bad", ["../escape.json", "/abs/escape.json", "."])
def test_materialize_metrics_rejects_escaping_paths(tmp_path: Path, bad: str) -> None:
    local = tmp_path / "local"
    _write_remote_files(local, metrics='{"a": 2}')
    assert _materialize_metrics(local, bad) is None
    assert not (tmp_path / "escape.json").exists()
    pool = SkyPilotWorkerPool(client=_noop_client())
    outcome = pool._build_outcome("SUCCEEDED", local, bad)
    assert outcome.status == "failed"
    assert outcome.cap_exceeded is False


def test_build_outcome_nested_metrics_path(tmp_path: Path) -> None:
    _write_remote_files(tmp_path, metrics='{"a": 3}')
    pool = SkyPilotWorkerPool(client=_noop_client())
    outcome = pool._build_outcome("SUCCEEDED", tmp_path, "results/m.json")
    assert outcome.metrics == {"a": 3.0}


@pytest.mark.parametrize(
    ("base", "run_id"),
    [
        ("paperstein", UUID(int=0x1234)),
        ("Weird_Name!!", "ABCDEF0123456789"),
        ("9lives", "x"),
        ("!!!", "abc"),
        ("a" * 80, UUID(int=0xFFFFFFFF)),
    ],
)
def test_unique_cluster_name_is_valid(base: str, run_id: object) -> None:
    name = unique_cluster_name(base, run_id)
    assert len(name) <= 35
    assert re.fullmatch(r"[a-z][a-z0-9-]*[a-z0-9]", name)


def test_unique_cluster_name_values() -> None:
    assert unique_cluster_name("paperstein", UUID(int=0xABCDEF12)) == "paperstein-abcdef12"
    assert unique_cluster_name("!!!", "abc") == "paperstein-abc"
    assert unique_cluster_name("9x", "abc") == "p9x-abc"


async def test_run_experiment_uses_unique_cluster_and_tears_down(
    fake_sky: types.ModuleType, tmp_path: Path
) -> None:
    remote = tmp_path / "synced"
    _write_remote_files(remote, metrics='{"s": 1}')
    client = FakeSkyClient(states=["SUCCEEDED"], local_dir=remote)
    pool = SkyPilotWorkerPool(client=client, poll_interval=0)
    run = _run()
    outcome = await pool.run_experiment(run, tmp_path)
    assert outcome.status == "succeeded"
    assert client.launch_cluster == unique_cluster_name(DEFAULT_CLUSTER_NAME, run.id)
    assert client.downed == [client.launch_cluster]
    assert client.cancelled == []


async def test_run_experiment_tears_down_and_cancels_on_error(
    fake_sky: types.ModuleType, tmp_path: Path
) -> None:
    client = FakeSkyClient(states=["RUNNING"], local_dir=tmp_path)
    client.fail_on = {"poll"}
    pool = SkyPilotWorkerPool(client=client, poll_interval=0)
    with pytest.raises(RuntimeError, match="poll boom"):
        await pool.run_experiment(_run(), tmp_path)
    assert client.cancelled == [(client.launch_cluster, 42)]
    assert client.downed == [client.launch_cluster]


async def test_run_experiment_launch_failure_downs_without_cancel(
    fake_sky: types.ModuleType, tmp_path: Path
) -> None:
    client = FakeSkyClient(states=["RUNNING"], local_dir=tmp_path)
    client.fail_on = {"launch"}
    pool = SkyPilotWorkerPool(client=client, poll_interval=0)
    with pytest.raises(RuntimeError, match="launch boom"):
        await pool.run_experiment(_run(), tmp_path)
    assert client.cancelled == []
    assert client.downed == [client.launch_cluster]


async def test_run_experiment_cancellation_cancels_job_and_downs(
    fake_sky: types.ModuleType, tmp_path: Path
) -> None:
    client = FakeSkyClient(states=["RUNNING"], local_dir=tmp_path)
    client.fail_on = {"hang"}
    pool = SkyPilotWorkerPool(client=client, poll_interval=0)
    task = asyncio.create_task(pool.run_experiment(_run(), tmp_path))
    await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert client.cancelled == [(client.launch_cluster, 42)]
    assert client.downed == [client.launch_cluster]


async def test_teardown_errors_are_logged_not_raised(
    fake_sky: types.ModuleType, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    remote = tmp_path / "synced"
    _write_remote_files(remote, metrics='{"s": 1}')
    client = FakeSkyClient(states=["SUCCEEDED"], local_dir=remote)
    client.fail_on = {"down"}
    pool = SkyPilotWorkerPool(client=client, poll_interval=0)
    with caplog.at_level(logging.ERROR):
        outcome = await pool.run_experiment(_run(), tmp_path)
    assert outcome.status == "succeeded"
    assert "tear down cluster" in caplog.text


async def test_cancel_failure_does_not_mask_original_error(
    fake_sky: types.ModuleType, tmp_path: Path
) -> None:
    client = FakeSkyClient(states=["RUNNING"], local_dir=tmp_path)
    client.fail_on = {"poll", "cancel", "down"}
    pool = SkyPilotWorkerPool(client=client, poll_interval=0)
    with pytest.raises(RuntimeError, match="poll boom"):
        await pool.run_experiment(_run(), tmp_path)
    assert client.downed == [client.launch_cluster]


# --- Real SkyPilot log decoration (captured from a Scholar run) -------------

_DECORATED_LOG = (
    "\x1b[2m└── \x1b[0mJob started. Streaming logs...\n"
    "\x1b[36m(setup pid=3307030)\x1b[0m Installed Python 3.14.10 in 3.16s\n"
    "\x1b[36m(paperstein-experiment, pid=3307128)\x1b[0m PAPERSTEIN_METRICS_BEGIN\n"
    '\x1b[36m(paperstein-experiment, pid=3307128)\x1b[0m {"accuracy": 0.5}\n'
    "\x1b[36m(paperstein-experiment, pid=3307128)\x1b[0m \n"
    "\x1b[36m(paperstein-experiment, pid=3307128)\x1b[0m PAPERSTEIN_METRICS_END\n"
)


def test_build_outcome_parses_decorated_skypilot_log(tmp_path: Path) -> None:
    (tmp_path / "run.log").write_text(_DECORATED_LOG, encoding="utf-8")

    outcome = SkyPilotWorkerPool(
        client=FakeSkyClient(states=[], local_dir=tmp_path)
    )._build_outcome("SUCCEEDED", tmp_path, "metrics.json")

    assert outcome.status == "succeeded"
    assert outcome.metrics == {"accuracy": 0.5}
    assert outcome.log_tail is not None
    assert "\x1b" not in outcome.log_tail


def test_build_outcome_detects_decorated_timeout_sentinel(tmp_path: Path) -> None:
    log = "\x1b[36m(paperstein-experiment, pid=7)\x1b[0m PAPERSTEIN_TIMEOUT\n"
    (tmp_path / "run.log").write_text(log, encoding="utf-8")

    outcome = SkyPilotWorkerPool(
        client=FakeSkyClient(states=[], local_dir=tmp_path)
    )._build_outcome("FAILED", tmp_path, "metrics.json")

    assert outcome.cap_exceeded is True


async def test_run_experiment_expands_home_in_downloaded_path(
    fake_sky: types.ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    _write_remote_files(tmp_path / "sky_logs" / "job", metrics='{"score": 1.0}')
    client = FakeSkyClient(states=["SUCCEEDED"], local_dir=Path("~/sky_logs/job"))
    pool = SkyPilotWorkerPool(client=client, poll_interval=0)
    spec = RunSpec(setup=[], run=["true"], metrics_path="metrics.json")

    outcome = await pool.run_experiment(_run(run_spec=spec), tmp_path)

    assert outcome.status == "succeeded"
    assert outcome.metrics == {"score": 1.0}


def test_ensure_skyignore_writes_default_and_keeps_existing(tmp_path: Path) -> None:
    # Without a .skyignore SkyPilot applies .gitignore negations wrongly, so one is written.
    ensure_skyignore(tmp_path)
    assert (tmp_path / ".skyignore").read_text() == ".venv/\n__pycache__/\n"
    (tmp_path / ".skyignore").write_text("data/\n")
    ensure_skyignore(tmp_path)
    assert (tmp_path / ".skyignore").read_text() == "data/\n"


async def test_run_experiment_writes_skyignore(fake_sky: types.ModuleType, tmp_path: Path) -> None:
    remote = tmp_path / "synced"
    _write_remote_files(remote, metrics='{"score": 0.5}')
    client = FakeSkyClient(states=["SUCCEEDED"], local_dir=remote)
    pool = SkyPilotWorkerPool(client=client, poll_interval=0)

    await pool.run_experiment(_run(), tmp_path)

    assert (tmp_path / ".skyignore").exists()
