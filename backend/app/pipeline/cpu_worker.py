"""A local, CPU-only :class:`~app.pipeline.containers.WorkerPool` implementation.

:class:`SubprocessWorkerPool` executes each :class:`~app.models.ExperimentRun`
as a bounded local subprocess rather than a Docker or cluster container. It is
the fast, dependency-free executor used for development and in CI: a CPU
experiment that runs in seconds produces real metrics, so the whole
verify/report half of the pipeline is exercised end to end without a Docker
socket, a GPU, or a reachable cluster. The GPU/cluster executor (a SkyPilot-backed
pool, a later PR) implements the *same* :class:`~app.pipeline.containers.WorkerPool`
seam, so the orchestrator, queue, verify gate, and report layer are unchanged by
the choice of executor.

The experiment contract (the convention a repository must follow so this pool
can run it) is deliberately minimal and shell-free:

* The pool runs a **command** in the run's ``repo_dir`` — by default
  ``python experiment.py --experiment-id <experiment_id> --variant <baseline|fixed>``.
  The argv is built from validated values and passed to the subprocess without a
  shell, so a repository or experiment id can never inject a command.
* The experiment writes its results as a JSON object of ``name -> number`` to a
  **metrics file** in ``repo_dir`` (default ``metrics.json``). The pool reads
  that file after a clean exit and returns it as the
  :class:`~app.pipeline.containers.ExperimentOutcome`'s ``metrics`` — the exact
  map :func:`app.pipeline.verify.reproduced` compares baseline against fixed.

Resource bounds. The pool enforces a per-run **memory ceiling** on Linux via
``resource.setrlimit(RLIMIT_AS, ...)`` applied in the child before it execs, so
an experiment that allocates past the ceiling is killed by the OS; such a run is
reported as a resource rejection (``cap_exceeded=True``), which the queue turns
into the Project's ``rejected`` ("lack of compute") transition. The ceiling is a
hard guarantee only on Linux (where production, CI, and the cluster run); on
platforms that do not enforce ``RLIMIT_AS`` (notably macOS used for local
development) it is skipped and the run is unbounded in memory. The
per-experiment **wall-clock cap** is enforced by the caller
(:class:`~app.pipeline.queue.ExperimentQueue` wraps ``run_experiment`` in
:func:`asyncio.wait_for`); the pool additionally self-bounds with its own
wall-clock so it is safe to drive directly, and a self-timeout is likewise a
resource rejection.

Every other non-zero exit (a crash, a missing/malformed metrics file, a
non-numeric metric) is an ordinary run **failure** (``status="failed"``,
``cap_exceeded=False``), never a resource rejection — only the memory ceiling and
the wall-clock cap map to ``cap_exceeded``.
"""

from __future__ import annotations

import asyncio
import json
import resource
import signal
import sys
from pathlib import Path

from app.models import ExperimentRun, RunVariant
from app.pipeline.containers import ExperimentOutcome

DEFAULT_METRICS_FILENAME = "metrics.json"
"""The file an experiment writes its ``name -> number`` metrics JSON into."""

DEFAULT_WALLCLOCK_SECONDS: float = 3600.0
"""The pool's own per-run wall-clock self-bound (seconds).

The queue already bounds each run with its own ``asyncio.wait_for``; this is a
defensive second bound so the pool is safe to drive directly. A breach is a
resource rejection (``cap_exceeded``), mirroring the queue's timeout handling."""

DEFAULT_MEMORY_MB: int = 4096
"""The per-run address-space ceiling (megabytes) applied to the child on POSIX."""

# Default argv template. Placeholders are substituted per run with validated
# values; the list form means no shell is ever involved (no injection surface).
_DEFAULT_COMMAND: tuple[str, ...] = (
    sys.executable,
    "experiment.py",
    "--experiment-id",
    "{experiment_id}",
    "--variant",
    "{variant}",
)

_MB = 1024 * 1024


def _limit_memory(memory_mb: int) -> None:  # pragma: no cover - runs in the child process
    """Best-effort address-space ceiling applied in the child before it execs.

    Runs between ``fork`` and ``exec`` (as a subprocess ``preexec_fn``), so it
    executes in the child and is not covered by the parent's coverage run. Sets
    both the soft and hard ``RLIMIT_AS`` so an allocation past ``memory_mb``
    fails in the child and the experiment is killed, which the pool reports as a
    resource rejection.

    It is **best effort**: some platforms (notably macOS) do not enforce
    ``RLIMIT_AS`` and raise when it is set. Rather than abort the whole spawn
    there (a ``preexec_fn`` exception fails the launch), the error is swallowed
    so the experiment still runs — unbounded on those platforms. The ceiling is
    a hard guarantee only on Linux, which is where production, CI, and the
    cluster run; local macOS development simply runs without the cap.
    """
    ceiling = memory_mb * _MB
    try:
        resource.setrlimit(resource.RLIMIT_AS, (ceiling, ceiling))
    except ValueError, OSError:
        # RLIMIT_AS unsupported/unsettable on this platform (e.g. macOS): run
        # without the memory cap rather than failing the launch.
        pass


class SubprocessWorkerPool:
    """A :class:`~app.pipeline.containers.WorkerPool` that runs experiments locally.

    Satisfies the :class:`~app.pipeline.containers.WorkerPool` Protocol
    structurally (no inheritance), so it slots into the provider seam exactly
    like the test fakes and the future cluster pool. Construction is pure: it
    only records configuration and opens no process until :meth:`run_experiment`
    is called.

    ``command`` is the argv template run in each run's ``repo_dir``; its
    ``{experiment_id}`` and ``{variant}`` placeholders are substituted per run.
    ``metrics_filename`` is the file the experiment writes its metrics JSON into.
    ``wallclock_seconds`` and ``memory_mb`` are the pool's self-enforced resource
    bounds (the memory ceiling is POSIX-only and applied in the child).
    """

    def __init__(
        self,
        *,
        command: tuple[str, ...] = _DEFAULT_COMMAND,
        metrics_filename: str = DEFAULT_METRICS_FILENAME,
        wallclock_seconds: float = DEFAULT_WALLCLOCK_SECONDS,
        memory_mb: int = DEFAULT_MEMORY_MB,
    ) -> None:
        self.command = command
        self.metrics_filename = metrics_filename
        self.wallclock_seconds = wallclock_seconds
        self.memory_mb = memory_mb

    def _argv(self, experiment_id: str, variant: RunVariant) -> list[str]:
        """Build the concrete argv for a run from the command template.

        Each template token is formatted with the run's ``experiment_id`` and
        ``variant``; tokens without a placeholder pass through unchanged. The
        result is a plain argv list executed with no shell.
        """
        return [
            token.format(experiment_id=experiment_id, variant=variant) for token in self.command
        ]

    def _read_metrics(self, repo_dir: Path) -> dict[str, float]:
        """Read and validate the experiment's metrics file under ``repo_dir``.

        Returns the parsed ``name -> number`` map. Raises ``ValueError`` when the
        file is missing, is not a JSON object, or holds a non-numeric value, so
        the caller records an ordinary run failure (never a resource rejection).
        Booleans are rejected even though they are ``int`` in Python, since a
        metric is a measured number.
        """
        path = repo_dir / self.metrics_filename
        try:
            raw = path.read_text(encoding="utf-8")
        except OSError as exc:
            raise ValueError(f"metrics file {self.metrics_filename!r} was not written") from exc
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ValueError(f"metrics file {self.metrics_filename!r} is not valid JSON") from exc
        if not isinstance(parsed, dict):
            raise ValueError(f"metrics file {self.metrics_filename!r} must be a JSON object")
        metrics: dict[str, float] = {}
        for name, value in parsed.items():
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise ValueError(f"metric {name!r} is not a number")
            metrics[name] = float(value)
        return metrics

    async def run_experiment(self, run: ExperimentRun, repo_dir: Path) -> ExperimentOutcome:
        """Execute ``run`` as a bounded subprocess in ``repo_dir``.

        Launches the configured command in ``repo_dir`` with the memory ceiling
        applied in the child (POSIX), bounded by the pool's wall-clock. On a
        clean (exit 0) run the metrics file is read and returned as a
        ``succeeded`` outcome. A wall-clock self-timeout or a child killed by the
        OS for breaching the memory ceiling is a resource rejection
        (``cap_exceeded=True``). Any other non-zero exit, or a missing/malformed
        metrics file, is an ordinary ``failed`` outcome (``cap_exceeded=False``).
        """
        argv = self._argv(str(run.experiment_id), run.variant)
        preexec = None if sys.platform == "win32" else lambda: _limit_memory(self.memory_mb)
        process = await asyncio.create_subprocess_exec(
            *argv,
            cwd=str(repo_dir),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            preexec_fn=preexec,  # noqa: PLW1509 - bounded, trusted argv; sets child rlimits
        )
        try:
            stdout, _ = await asyncio.wait_for(
                process.communicate(), timeout=self.wallclock_seconds
            )
        except TimeoutError:
            process.kill()
            await process.wait()
            return ExperimentOutcome(status="failed", cap_exceeded=True)

        if process.returncode == 0:
            try:
                metrics = self._read_metrics(repo_dir)
            except ValueError:
                return ExperimentOutcome(status="failed", cap_exceeded=False)
            return ExperimentOutcome(metrics=metrics, status="succeeded")

        # A child killed by SIGKILL/SIGSEGV after breaching the address-space
        # ceiling is a resource rejection; any other non-zero exit is an ordinary
        # failure. On POSIX a signal death is reported as a negative return code.
        if process.returncode in (-signal.SIGKILL, -signal.SIGSEGV):
            return ExperimentOutcome(status="failed", cap_exceeded=True)
        return ExperimentOutcome(status="failed", cap_exceeded=False)


__all__ = ["SubprocessWorkerPool"]
