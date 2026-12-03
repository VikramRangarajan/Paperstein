"""A remote, SkyPilot-backed :class:`~app.pipeline.containers.WorkerPool`.

:class:`SkyPilotWorkerPool` is the second concrete :class:`WorkerPool` (the first
is the local :class:`~app.pipeline.cpu_worker.SubprocessWorkerPool`). Instead of
running an experiment as a local subprocess it submits it as a SkyPilot task
against whatever SkyPilot cluster/context is configured — in production the
user's university **SLURM** cluster. It consumes the *same* inputs the subprocess
pool does (the agent-owned :class:`~app.models.RunSpec` carried on
``ExperimentRun.run_spec`` and the server-owned
:class:`~app.pipeline.cpu_worker.ResourceEnvelope`) and returns the *same*
:class:`~app.pipeline.containers.ExperimentOutcome`, so the orchestrator, queue,
verify gate, and report layer are entirely unchanged by the choice of pool.

Backend-agnostic by design. The pool never names SLURM in code: it issues a
SkyPilot task against the configured cluster/context, and *which* target that is
(a SLURM login node, or a local ``sky local up`` Kubernetes for smoke-testing) is
**configuration**, read from the environment into a small typed
:class:`SkyPilotConfig` (:func:`SkyPilotConfig.from_env`) — cluster name/context
plus the optional GPU accelerator the :class:`ResourceEnvelope` maps onto. No SSH
keys or cluster secrets are read here; those live in SkyPilot's own config/SSH
setup and are documented in ``.env.example`` only as the identifiers to set.

The submit-and-poll shape. The SkyPilot Python SDK is asynchronous-via-futures:
calls like ``sky.launch`` return a *request id* resolved by a **blocking**
``sky.get(...)``. Because :meth:`run_experiment` runs inside the FastAPI event
loop, every blocking SDK call is run through :func:`asyncio.to_thread` so the
loop is never blocked while a multi-hour cluster job runs. All of that SDK
contact is funnelled through one small injectable boundary — the
:class:`SkyClient` Protocol — which the pool defaults to the real
:class:`_RealSkyClient` (a thin wrapper over the ``sky`` module) but which tests
substitute with a fake returning canned request-ids / states / downloaded files.
That keeps the orchestration logic (task/resources translation, state
classification, metrics parsing, the download coordination) fully testable
without a cluster; the only genuinely-unreachable lines — the actual ``sky.*``
calls that need a real cluster — live in :class:`_RealSkyClient` under a narrow
``# pragma: no cover``.

Terminal-state mapping. After the job reaches a terminal state the pool
downloads the metrics file and logs back locally and builds the outcome exactly
like the subprocess pool: ``SUCCEEDED`` parses ``metrics.json`` into a
``succeeded`` outcome (a missing/malformed synced file is an ordinary failure, as
in the subprocess pool); a wall-clock/time-limit ``TIMEOUT`` or an
``OUT_OF_MEMORY`` / resource-cap breach (``FAILED_NO_RESOURCE``) is a resource
rejection (``status="failed"``, ``cap_exceeded=True``) — the "rejected for lack
of compute" path the queue turns into Project → ``rejected``; any other terminal
failure is an ordinary failure (``cap_exceeded=False``).
"""

from __future__ import annotations

import asyncio
import math
import os
import shlex
from pathlib import Path
from typing import Protocol, runtime_checkable

from pydantic import BaseModel

from app.models import ExperimentRun, RunSpec
from app.pipeline.containers import ExperimentOutcome
from app.pipeline.cpu_worker import DEFAULT_METRICS_FILENAME, ResourceEnvelope
from app.pipeline.metrics_io import log_tail, read_metrics

# --- Configuration ---------------------------------------------------------

_CLUSTER_ENV = "SKYPILOT_CLUSTER_NAME"
_ACCELERATOR_ENV = "SKYPILOT_ACCELERATOR"
_REGION_ENV = "SKYPILOT_REGION"
_INFRA_ENV = "SKYPILOT_INFRA"

DEFAULT_CLUSTER_NAME = "paperstein"
"""The SkyPilot cluster name used when ``SKYPILOT_CLUSTER_NAME`` is unset.

``sky.launch`` reuses a cluster by name (or provisions one on the configured
cloud/context), so a stable default means repeated runs land on the same target.
Overridable per deployment via the env var."""

DEFAULT_ACCELERATOR: str | None = None
"""The GPU accelerator requested when ``SKYPILOT_ACCELERATOR`` is unset.

``None`` (CPU-only) by default; a GPU is opt-in, e.g. ``SKYPILOT_ACCELERATOR=A30:1``.
Maps onto ``sky.Resources(accelerators=...)``. An empty env value also selects
no accelerator."""

HARD_WALLCLOCK_CAP_SECONDS: float = 4 * 60 * 60.0
"""The hard time cap (4 hours) the pool never exceeds for a cluster job.

The :class:`ResourceEnvelope`'s ``wallclock_seconds`` is clamped to this ceiling
when mapped to the job's time limit, so a runaway envelope can never ask the
cluster for an unbounded job."""

# Remote paths on the cluster node. SkyPilot uploads ``Task.workdir`` to
# ``~/sky_workdir`` and runs the job from inside it, so metrics paths are
# relative to that directory.
_REMOTE_WORKDIR = "~/sky_workdir"
_REMOTE_LOG_FILENAME = "run.log"

TIMEOUT_SENTINEL = "PAPERSTEIN_TIMEOUT"
"""Line the run script echoes when ``timeout`` kills the workload (exit 124).

``_build_outcome`` finds it in the downloaded log and classifies the run as a
resource rejection, since the job itself then ends as an ordinary ``FAILED``."""

_TIMEOUT_KILL_GRACE_SECONDS = 30
_TIMEOUT_EXIT_CODE = 124


class SkyPilotConfig(BaseModel):
    """The typed, env-derived SkyPilot target configuration.

    ``cluster_name`` is the SkyPilot cluster the task runs on (reused by name).
    ``accelerator`` is the GPU type:count string mapped onto
    ``sky.Resources(accelerators=...)`` (``None`` for a CPU-only target).
    ``infra`` selects the SkyPilot target (e.g. ``slurm/scholar``; ``None`` lets
    SkyPilot choose). ``region`` optionally pins the cloud region/zone; SkyPilot
    rejects it together with ``infra``. None of these are secrets;
    SSH/cluster credentials live in SkyPilot's own config, not here.
    """

    cluster_name: str = DEFAULT_CLUSTER_NAME
    accelerator: str | None = DEFAULT_ACCELERATOR
    region: str | None = None
    infra: str | None = None

    @classmethod
    def from_env(cls, env: dict[str, str] | None = None) -> SkyPilotConfig:
        """Build a config from environment variables (defaults when unset).

        Reads ``SKYPILOT_CLUSTER_NAME`` (default :data:`DEFAULT_CLUSTER_NAME`),
        ``SKYPILOT_ACCELERATOR`` (default :data:`DEFAULT_ACCELERATOR`; an
        explicitly empty value selects *no* accelerator for a CPU-only target),
        and the optional ``SKYPILOT_REGION`` and ``SKYPILOT_INFRA`` (empty = unset).
        Pure aside from the env read:
        ``env`` is injectable so tests drive every branch without mutating the
        process environment.
        """
        source = os.environ if env is None else env
        cluster_name = source.get(_CLUSTER_ENV) or DEFAULT_CLUSTER_NAME
        if _ACCELERATOR_ENV in source:
            # An explicitly set (even empty) value wins: empty -> no accelerator.
            raw_accel = source[_ACCELERATOR_ENV]
            accelerator = raw_accel or None
        else:
            accelerator = DEFAULT_ACCELERATOR
        region = source.get(_REGION_ENV) or None
        infra = source.get(_INFRA_ENV) or None
        return cls(cluster_name=cluster_name, accelerator=accelerator, region=region, infra=infra)


# --- Terminal-state classification (pure) ----------------------------------

# SkyPilot job states (names) that mean the job ran out of granted compute: a
# wall-clock/time-limit expiry, an out-of-memory kill, or the scheduler refusing
# the resource request. These map to a *resource rejection* (cap_exceeded),
# which the queue turns into the Project's ``rejected`` ("lack of compute")
# transition — distinct from an ordinary run failure. The names cover both the
# plain ``JobStatus`` surface and the cluster/SLURM-reported states a SkyPilot
# target can relay for a killed job.
_CAP_EXCEEDED_STATES: frozenset[str] = frozenset(
    {"TIMEOUT", "OUT_OF_MEMORY", "OOM", "FAILED_NO_RESOURCE"}
)

_SUCCEEDED_STATE = "SUCCEEDED"


def classify_terminal_state(state: str) -> tuple[bool, bool]:
    """Classify a terminal SkyPilot job ``state`` name into ``(succeeded, cap_exceeded)``.

    Pure. ``SUCCEEDED`` -> ``(True, False)``. A time-limit ``TIMEOUT``, an
    ``OUT_OF_MEMORY``/``OOM`` kill, or a ``FAILED_NO_RESOURCE`` scheduler refusal
    -> ``(False, True)`` (a resource rejection the queue routes to Project →
    ``rejected``). Any other terminal state (``FAILED``, ``FAILED_SETUP``,
    ``FAILED_DRIVER``, ``CANCELLED``, ...) -> ``(False, False)`` (an ordinary
    failure). Case-insensitive so a relayed lowercase state still classifies.
    """
    normalized = state.strip().upper()
    if normalized == _SUCCEEDED_STATE:
        return (True, False)
    if normalized in _CAP_EXCEEDED_STATES:
        return (False, True)
    return (False, False)


# --- The injectable SDK boundary -------------------------------------------


@runtime_checkable
class SkyClient(Protocol):
    """The thin, injectable boundary over the asynchronous SkyPilot SDK.

    Every method is ``async`` and returns a resolved value: the real
    implementation (:class:`_RealSkyClient`) submits the blocking SDK future and
    resolves it via :func:`asyncio.to_thread` + ``sky.get`` so the event loop is
    never blocked, while tests substitute a fake returning canned values. This is
    the single seam through which the pool touches ``sky``; nothing else imports
    the SDK, so all orchestration around these calls is cluster-free testable.
    """

    async def launch(self, task: object, cluster_name: str) -> int:
        """Launch ``task`` on ``cluster_name`` and return the resolved job id."""
        ...  # pragma: no cover - Protocol stub

    async def job_status(self, cluster_name: str, job_id: int) -> str:
        """Return the (possibly non-terminal) state name of ``job_id``."""
        ...  # pragma: no cover - Protocol stub

    async def download_logs(self, cluster_name: str, job_id: int) -> str:
        """Download ``job_id``'s files/logs locally and return the local dir."""
        ...  # pragma: no cover - Protocol stub


_TERMINAL_STATES: frozenset[str] = frozenset(
    {
        "SUCCEEDED",
        "FAILED",
        "FAILED_SETUP",
        "FAILED_DRIVER",
        "FAILED_PRECHECKS",
        "FAILED_CONTROLLER",
        "FAILED_NO_RESOURCE",
        "CANCELLED",
        "TIMEOUT",
        "OUT_OF_MEMORY",
        "OOM",
    }
)

_POLL_INTERVAL_SECONDS: float = 10.0


def is_terminal_state(state: str) -> bool:
    """Return whether ``state`` is a terminal SkyPilot job state (case-insensitive).

    Pure. Used by the poll loop to decide when a job has stopped and its files
    can be synced back. A non-terminal state (``PENDING``, ``RUNNING``,
    ``SETTING_UP``, ...) means keep polling.
    """
    return state.strip().upper() in _TERMINAL_STATES


def _log_has_timeout_sentinel(log_path: Path) -> bool:
    """Return whether the downloaded log contains the :data:`TIMEOUT_SENTINEL` line."""
    try:
        text = log_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False
    return TIMEOUT_SENTINEL in text.splitlines()


class _RealSkyClient:  # pragma: no cover - thin wiring to the real SkyPilot SDK; needs a cluster
    """The default :class:`SkyClient`: a thin wrapper over the real ``sky`` SDK.

    Each method runs the blocking SkyPilot SDK call in a worker thread via
    :func:`asyncio.to_thread` and resolves the returned request id with
    ``sky.get`` (``download_logs`` resolves itself), so the FastAPI event loop is
    never blocked. These are the only
    genuinely-unreachable lines in this module: they need a reachable SkyPilot
    cluster (SLURM/k8s), which CI does not have. Everything that builds the task,
    maps resources, classifies states, parses metrics, and coordinates the
    download is pure/testable and driven by a fake :class:`SkyClient`.
    """

    async def launch(self, task: object, cluster_name: str) -> int:
        import sky

        request_id = await asyncio.to_thread(sky.launch, task, cluster_name=cluster_name)  # type: ignore[arg-type]
        job_id, _handle = await asyncio.to_thread(sky.get, request_id)
        return int(job_id)  # type: ignore[arg-type]

    async def job_status(self, cluster_name: str, job_id: int) -> str:
        import sky

        request_id = await asyncio.to_thread(sky.job_status, cluster_name, [job_id])
        statuses = await asyncio.to_thread(sky.get, request_id)
        status = statuses.get(job_id)
        return "" if status is None else status.value

    async def download_logs(self, cluster_name: str, job_id: int) -> str:
        import sky

        # Unlike the other calls, ``sky.download_logs`` blocks and returns the
        # resolved ``{job_id: local_path}`` mapping itself, not a request id.
        mapping = await asyncio.to_thread(sky.download_logs, cluster_name, [str(job_id)])
        return mapping[str(job_id)]


# --- Task / Resources translation (pure) -----------------------------------


def _timeout_wrapped(body: str, timeout_seconds: float) -> str:
    """Wrap the workload ``body`` in ``timeout`` so the time limit is enforced.

    The body runs in ``bash -c`` (shell-quoted) under ``timeout -k``. On exit
    code 124 the script echoes :data:`TIMEOUT_SENTINEL` and always exits with
    the workload's own code.
    """
    seconds = max(1, math.ceil(timeout_seconds))
    return (
        f"timeout -k {_TIMEOUT_KILL_GRACE_SECONDS} {seconds} bash -c {shlex.quote(body)}\n"
        "rc=$?\n"
        f'if [ "$rc" -eq {_TIMEOUT_EXIT_CODE} ]; then echo {TIMEOUT_SENTINEL}; fi\n'
        'exit "$rc"'
    )


class TaskSpec(BaseModel):
    """A SkyPilot-agnostic description of the task to submit (pure value).

    Produced by :meth:`SkyPilotWorkerPool._build_task_spec` from a
    :class:`~app.models.RunSpec` + :class:`ResourceEnvelope`, then handed to
    :meth:`SkyPilotWorkerPool._to_sky_task` which turns it into a real
    ``sky.Task`` + ``sky.Resources``. Splitting the translation into a pure value
    (fully assertable in tests) and the SDK object construction keeps the
    RunSpec→Task and Envelope→Resources mappings verifiable without importing
    ``sky``.

    ``setup`` / ``run`` are the shell lines (newline-joined on the remote),
    ``metrics_remote_path`` is where the task writes metrics on the node,
    ``workdir`` is the local repo synced up, ``cpus`` / ``memory_mb`` /
    ``accelerator`` / ``region`` / ``infra`` map to ``sky.Resources``, and
    ``timeout_seconds`` is the clamped hard time cap.
    """

    setup: list[str]
    run: list[str]
    metrics_remote_path: str
    log_remote_path: str
    workdir: str
    cpus: int
    memory_mb: int
    accelerator: str | None
    region: str | None
    infra: str | None = None
    timeout_seconds: float


class SkyPilotWorkerPool:
    """A :class:`~app.pipeline.containers.WorkerPool` backed by SkyPilot.

    Satisfies the :class:`WorkerPool` Protocol structurally (no inheritance), so
    it slots into the provider seam exactly like the subprocess pool and the test
    fakes. Construction is pure: it records the server-owned
    :class:`ResourceEnvelope`, the env-derived :class:`SkyPilotConfig`, and the
    injectable :class:`SkyClient` (defaulting to the real
    :class:`_RealSkyClient`), and touches no cluster until
    :meth:`run_experiment` is called.

    ``envelope`` is the compute policy; ``config`` the target (defaulting to
    :meth:`SkyPilotConfig.from_env`); ``client`` the SDK boundary tests
    substitute; ``metrics_filename`` the file the default (no-run-spec) contract
    reads; ``poll_interval`` the gap between terminal-state polls.
    """

    def __init__(
        self,
        *,
        envelope: ResourceEnvelope | None = None,
        config: SkyPilotConfig | None = None,
        client: SkyClient | None = None,
        metrics_filename: str = DEFAULT_METRICS_FILENAME,
        poll_interval: float = _POLL_INTERVAL_SECONDS,
    ) -> None:
        self.envelope = envelope or ResourceEnvelope()
        self.config = config or SkyPilotConfig.from_env()
        self._client: SkyClient = client or _RealSkyClient()
        self.metrics_filename = metrics_filename
        self.poll_interval = poll_interval

    def _metrics_relpath(self, run: ExperimentRun) -> str:
        """Return the metrics path (relative to the run dir) for ``run``.

        The agent-owned :class:`~app.models.RunSpec` names it via
        ``metrics_path``; without a run-spec the default contract reads
        ``metrics_filename`` (``metrics.json``).
        """
        if run.run_spec is not None:
            return RunSpec.model_validate(run.run_spec).metrics_path
        return self.metrics_filename

    def _commands_for(self, run: ExperimentRun) -> tuple[list[str], list[str]]:
        """Return the ``(setup, run)`` shell lines for ``run``.

        A run carrying a :class:`~app.models.RunSpec` contributes its
        ``setup``/``run`` lines; the default (no-run-spec) contract runs the
        fixed ``python experiment.py --experiment-id ... --variant ...`` as its
        single run line with no setup, mirroring the subprocess pool's default.
        """
        if run.run_spec is not None:
            spec = RunSpec.model_validate(run.run_spec)
            return (list(spec.setup), list(spec.run))
        default_run = (
            f"python experiment.py --experiment-id {run.experiment_id} --variant {run.variant}"
        )
        return ([], [default_run])

    def _build_task_spec(self, run: ExperimentRun, repo_dir: Path) -> TaskSpec:
        """Build the pure :class:`TaskSpec` for ``run`` from the envelope + config.

        Translates the RunSpec/default workload into setup+run lines, resolves
        the metrics path, maps the :class:`ResourceEnvelope` onto cpus/memory/
        accelerator and the hard-capped time limit, and records the local repo as
        the workdir synced up to the node. Pure: no SDK contact.
        """
        setup, run_lines = self._commands_for(run)
        metrics_relpath = self._metrics_relpath(run)
        timeout = min(self.envelope.wallclock_seconds, HARD_WALLCLOCK_CAP_SECONDS)
        return TaskSpec(
            setup=setup,
            run=run_lines,
            metrics_remote_path=f"{_REMOTE_WORKDIR}/{metrics_relpath}",
            log_remote_path=f"{_REMOTE_WORKDIR}/{_REMOTE_LOG_FILENAME}",
            workdir=str(repo_dir),
            cpus=self.envelope.cpus,
            memory_mb=self.envelope.memory_mb,
            accelerator=self.config.accelerator,
            region=self.config.region,
            infra=self.config.infra,
            timeout_seconds=timeout,
        )

    def _to_sky_task(self, spec: TaskSpec) -> object:
        """Turn a pure :class:`TaskSpec` into a real ``sky.Task`` + ``sky.Resources``.

        Imports ``sky`` lazily (so the module imports without the SDK present for
        pure-translation tests), builds a ``sky.Task`` whose ``setup`` is the
        joined setup lines and whose ``run`` script creates the remote run dir,
        runs the workload under ``timeout`` (see :func:`_timeout_wrapped`), and the
        resources carry cpus / memory (MB→GB) / accelerator / region / infra. The
        local repo is uploaded via ``Task.workdir`` and the job runs inside it.
        This is the only method that constructs SDK objects; it is driven in tests
        with a fake ``sky`` module injected so the exact mapping is asserted without a real cluster.
        """
        import sky

        setup_script = "\n".join(spec.setup) if spec.setup else None
        body = "\n".join(spec.run)
        run_script = _timeout_wrapped(body, spec.timeout_seconds)
        resources = sky.Resources(
            cpus=spec.cpus,
            memory=spec.memory_mb / 1024,
            accelerators=spec.accelerator,
            region=spec.region,
            infra=spec.infra,
        )
        task = sky.Task(name="paperstein-experiment", setup=setup_script, run=run_script)
        task.set_resources(resources)
        task.workdir = spec.workdir
        return task

    async def _await_terminal_state(self, job_id: int) -> str:
        """Poll ``job_id``'s status until it is terminal and return that state.

        Sleeps ``poll_interval`` between non-terminal polls so a multi-hour job
        does not spin, yielding the event loop each time (the status query itself
        is a non-blocking :class:`SkyClient` call, run off-thread in the real
        client). Returns the terminal state name for classification.
        """
        while True:
            state = await self._client.job_status(self.config.cluster_name, job_id)
            if is_terminal_state(state):
                return state
            await asyncio.sleep(self.poll_interval)

    def _build_outcome(
        self, state: str, local_dir: Path, metrics_relpath: str
    ) -> ExperimentOutcome:
        """Build the :class:`ExperimentOutcome` from a terminal ``state`` + synced files.

        Classifies ``state`` via :func:`classify_terminal_state`: a success parses
        the synced metrics file (reusing the shared
        :func:`app.pipeline.metrics_io.read_metrics` validator — a missing or
        malformed file is an ordinary failure, identical to the subprocess pool);
        a resource-cap breach is ``cap_exceeded``; any other terminal state is an
        ordinary failure. Every outcome carries the synced log file path as
        ``artifact_ref`` and a short shared ``log_tail``. Pure given the synced
        files on disk.
        """
        log_path = local_dir / _REMOTE_LOG_FILENAME
        log_ref = str(log_path)
        tail = log_tail(log_path)
        succeeded, cap_exceeded = classify_terminal_state(state)
        if not succeeded and _log_has_timeout_sentinel(log_path):
            cap_exceeded = True
        if cap_exceeded:
            return ExperimentOutcome(
                status="failed", artifact_ref=log_ref, log_tail=tail, cap_exceeded=True
            )
        if not succeeded:
            return ExperimentOutcome(
                status="failed", artifact_ref=log_ref, log_tail=tail, cap_exceeded=False
            )
        try:
            metrics = read_metrics(local_dir / metrics_relpath)
        except ValueError:
            return ExperimentOutcome(
                status="failed", artifact_ref=log_ref, log_tail=tail, cap_exceeded=False
            )
        return ExperimentOutcome(
            metrics=metrics, status="succeeded", artifact_ref=log_ref, log_tail=tail
        )

    async def run_experiment(self, run: ExperimentRun, repo_dir: Path) -> ExperimentOutcome:
        """Execute ``run`` on the configured SkyPilot cluster and return its outcome.

        Builds the task (RunSpec/default workload + the server-owned
        :class:`ResourceEnvelope` mapped to ``sky.Resources`` with the hard time
        cap), launches it through the injectable :class:`SkyClient` (non-blocking
        from the event loop's view — the real client runs the blocking SDK future
        off-thread), polls until the job reaches a terminal state, downloads the
        metrics file + logs back locally, then builds the
        :class:`ExperimentOutcome` exactly like the subprocess pool: a
        ``SUCCEEDED`` job parses the synced metrics (missing/malformed → ordinary
        failure), a ``TIMEOUT``/``OUT_OF_MEMORY``/resource-cap breach is a
        ``cap_exceeded`` resource rejection, any other terminal state is an
        ordinary failure. All ``sky.*`` contact is confined to the client and
        :meth:`_to_sky_task`.
        """
        spec = self._build_task_spec(run, repo_dir)
        task = self._to_sky_task(spec)
        job_id = await self._client.launch(task, self.config.cluster_name)
        state = await self._await_terminal_state(job_id)
        local_dir = Path(await self._client.download_logs(self.config.cluster_name, job_id))
        return self._build_outcome(state, local_dir, self._metrics_relpath(run))


__all__ = [
    "DEFAULT_ACCELERATOR",
    "DEFAULT_CLUSTER_NAME",
    "HARD_WALLCLOCK_CAP_SECONDS",
    "SkyClient",
    "SkyPilotConfig",
    "SkyPilotWorkerPool",
    "TIMEOUT_SENTINEL",
    "TaskSpec",
    "classify_terminal_state",
    "is_terminal_state",
]
