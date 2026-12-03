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

Two execution contracts. The pool supports two ways a run's workload is
described, chosen per run by whether the :class:`~app.models.ExperimentRun`
carries a :class:`~app.models.RunSpec` (its ``run_spec`` column):

* **Default contract (no run-spec).** When ``run.run_spec`` is ``None`` the pool
  runs the fixed command
  ``python experiment.py --experiment-id <experiment_id> --variant <baseline|fixed>``
  in the run's ``repo_dir``. The argv is built from validated values and passed
  to the subprocess **without a shell**, so a repository or experiment id can
  never inject a command, and the experiment writes its ``name -> number``
  metrics JSON to ``metrics.json`` (default). This path is unchanged from the
  pool's original behaviour.
* **Run-spec contract.** When ``run.run_spec`` is set, the agent (a later,
  *trusted* PR) has supplied a :class:`~app.models.RunSpec` carrying ``setup``
  and ``run`` **shell command lines** plus a ``metrics_path``. The pool runs each
  ``setup`` line then each ``run`` line, in order, in ``repo_dir`` **through a
  shell** (``asyncio.create_subprocess_shell``) so the intended shell semantics
  (pipes, redirects, ``&&``) are honoured, then reads the metrics from
  ``metrics_path``.

Trust boundary. The run-spec ``setup``/``run`` lines are shell commands from a
later-trusted agent, executed in the repository working directory under the same
wall-clock and memory bounds as the default path, and **never as root**. They
are an intentional shell surface owned by the trusted agent, not untrusted user
input; the default (no-run-spec) path stays argv/no-shell with no injection
surface at all. Resources are the *server's* policy, never the agent's: the pool
derives its bounds from a server-owned :class:`ResourceEnvelope`, and a RunSpec
carries only the workload.

Per-run logs are files. Every run writes its subprocess stdout **and** stderr to
a single per-run log file under ``repo_dir`` (``DEFAULT_LOG_FILENAME``); the
returned :class:`~app.pipeline.containers.ExperimentOutcome` carries that file's
path as ``artifact_ref`` and a short last-``LOG_TAIL_LINES``-lines ``log_tail``
convenience string. Full logs are always files an operator or the agent can grep
later — never inlined into the outcome or a database column.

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
non-numeric metric, a failing ``setup``/``run`` line) is an ordinary run
**failure** (``status="failed"``, ``cap_exceeded=False``), never a resource
rejection — only the memory ceiling and the wall-clock cap map to
``cap_exceeded``.
"""

from __future__ import annotations

import asyncio
import math
import os
import resource
import signal
import sys
from collections.abc import Callable, Mapping
from pathlib import Path

from pydantic import BaseModel

from app.models import ExperimentRun, RunSpec, RunVariant
from app.pipeline.containers import ExperimentOutcome
from app.pipeline.metrics_io import DEFAULT_LOG_TAIL_LINES, log_tail, read_metrics

DEFAULT_METRICS_FILENAME = "metrics.json"
"""The file an experiment writes its ``name -> number`` metrics JSON into."""

DEFAULT_LOG_FILENAME = "run.log"
"""The per-run log file (stdout + stderr) the pool writes under ``repo_dir``."""

LOG_TAIL_LINES: int = DEFAULT_LOG_TAIL_LINES
"""How many trailing lines of the per-run log file to carry inline as ``log_tail``.

Re-exported from :mod:`app.pipeline.metrics_io` so existing callers/tests that
import it from this module keep working; the tail logic itself is shared."""

DEFAULT_WALLCLOCK_SECONDS: float = 3600.0
"""The pool's own per-run wall-clock self-bound (seconds).

The queue already bounds each run with its own ``asyncio.wait_for``; this is a
defensive second bound so the pool is safe to drive directly. A breach is a
resource rejection (``cap_exceeded``), mirroring the queue's timeout handling."""

DEFAULT_MEMORY_MB: int = 4096
"""The per-run address-space ceiling (megabytes) applied to the child on POSIX."""

DEFAULT_CPUS: int = 1
"""The CPU-dev default CPU count carried on a :class:`ResourceEnvelope`."""


class ResourceEnvelope(BaseModel):
    """The **server-owned** compute policy for one experiment run.

    Resources are Paperstein's to decide, never the agent's: the agent supplies
    only the workload (a :class:`~app.models.RunSpec`), and this envelope carries
    the compute the server grants it — ``cpus``, a ``memory_mb`` address-space
    ceiling, and a ``wallclock_seconds`` cap. The defaults are the small CPU-dev
    policy used locally and in CI (1 CPU, 4096 MB, 1 hour); for the local
    :class:`SubprocessWorkerPool` they reduce to exactly the existing wall-clock
    and memory bounds. The larger GPU values (e.g. an A30 for four hours) become
    real only in the later SkyPilot-backed pool, which reads the same envelope.
    A :class:`~app.models.RunSpec` never sets any of these fields.
    """

    cpus: int = DEFAULT_CPUS
    memory_mb: int = DEFAULT_MEMORY_MB
    wallclock_seconds: float = DEFAULT_WALLCLOCK_SECONDS

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> ResourceEnvelope:
        """Build the envelope from ``PAPERSTEIN_RUN_*`` variables.

        Reads ``PAPERSTEIN_RUN_CPUS``, ``PAPERSTEIN_RUN_MEMORY_MB`` and
        ``PAPERSTEIN_RUN_WALLCLOCK_SECONDS`` (``os.environ`` when ``env`` is
        ``None``). Unset or empty values keep the defaults. A value that is not a
        positive number raises :class:`ValueError`, so a bad deployment config
        fails at startup rather than mid-run.
        """
        source = os.environ if env is None else env
        return cls(
            cpus=int(_positive_number(source, "PAPERSTEIN_RUN_CPUS", DEFAULT_CPUS, integer=True)),
            memory_mb=int(
                _positive_number(
                    source, "PAPERSTEIN_RUN_MEMORY_MB", DEFAULT_MEMORY_MB, integer=True
                )
            ),
            wallclock_seconds=_positive_number(
                source, "PAPERSTEIN_RUN_WALLCLOCK_SECONDS", DEFAULT_WALLCLOCK_SECONDS
            ),
        )


def _positive_number(
    env: Mapping[str, str], name: str, default: float, *, integer: bool = False
) -> float:
    """Return ``env[name]`` as a positive finite number, or ``default`` if unset/empty."""
    raw = env.get(name, "").strip()
    if not raw:
        return default
    try:
        value = int(raw) if integer else float(raw)
    except ValueError:
        raise ValueError(f"{name}={raw!r} is not a valid number") from None
    if not math.isfinite(value) or value <= 0:
        raise ValueError(f"{name}={raw!r} must be a positive number")
    return value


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

    ``command`` is the argv template run in each run's ``repo_dir`` by the
    default (no-run-spec) contract; its ``{experiment_id}`` and ``{variant}``
    placeholders are substituted per run. ``metrics_filename`` is the file the
    default contract reads metrics from, and ``log_filename`` is the per-run
    stdout/stderr log file written under ``repo_dir``.

    The pool's resource bounds come from a server-owned
    :class:`ResourceEnvelope`. ``envelope`` sets them directly; the legacy
    ``wallclock_seconds`` / ``memory_mb`` keyword arguments remain supported and,
    when given, override the corresponding envelope fields so existing callers
    keep working. The memory ceiling is POSIX-only and applied in the child.
    """

    def __init__(
        self,
        *,
        command: tuple[str, ...] = _DEFAULT_COMMAND,
        metrics_filename: str = DEFAULT_METRICS_FILENAME,
        log_filename: str = DEFAULT_LOG_FILENAME,
        envelope: ResourceEnvelope | None = None,
        wallclock_seconds: float | None = None,
        memory_mb: int | None = None,
    ) -> None:
        self.command = command
        self.metrics_filename = metrics_filename
        self.log_filename = log_filename
        # The server-owned compute policy. A default envelope is the CPU-dev
        # policy; the legacy wallclock_seconds=/memory_mb= kwargs override the
        # matching envelope fields so callers that pass them keep working.
        base = envelope or ResourceEnvelope()
        self.envelope = base.model_copy(
            update={
                key: value
                for key, value in (
                    ("wallclock_seconds", wallclock_seconds),
                    ("memory_mb", memory_mb),
                )
                if value is not None
            }
        )

    @property
    def wallclock_seconds(self) -> float:
        """The per-run wall-clock self-bound (seconds), from the envelope."""
        return self.envelope.wallclock_seconds

    @property
    def memory_mb(self) -> int:
        """The per-run address-space ceiling (megabytes), from the envelope."""
        return self.envelope.memory_mb

    def _argv(self, experiment_id: str, variant: RunVariant) -> list[str]:
        """Build the concrete argv for a run from the command template.

        Each template token is formatted with the run's ``experiment_id`` and
        ``variant``; tokens without a placeholder pass through unchanged. The
        result is a plain argv list executed with no shell.
        """
        return [
            token.format(experiment_id=experiment_id, variant=variant) for token in self.command
        ]

    def _read_metrics(self, repo_dir: Path, metrics_filename: str) -> dict[str, float]:
        """Read and validate the experiment's metrics file under ``repo_dir``.

        Delegates to the shared :func:`app.pipeline.metrics_io.read_metrics`
        validator (the single source of truth for what counts as a valid
        metric), resolving ``metrics_filename`` relative to ``repo_dir`` first.
        Raises ``ValueError`` when the file is missing, is not a JSON object, or
        holds a non-numeric value, so the caller records an ordinary run failure
        (never a resource rejection).
        """
        return read_metrics(repo_dir / metrics_filename)

    def _preexec_fn(self) -> Callable[[], None] | None:
        """Return the child ``preexec_fn`` that applies the memory ceiling, if any.

        ``None`` on Windows (no ``fork``/``preexec_fn`` there); elsewhere a
        callable that sets the address-space ceiling in the child before exec.
        """
        if sys.platform == "win32":  # pragma: no cover - CI/dev run on POSIX
            return None
        return lambda: _limit_memory(self.memory_mb)

    @staticmethod
    def _log_tail(log_path: Path) -> str | None:
        """Return the last :data:`LOG_TAIL_LINES` lines of ``log_path`` as a string.

        A short convenience tail carried inline on the outcome; the full log
        stays on disk at ``log_path`` for the agent to grep later. Delegates to
        the shared :func:`app.pipeline.metrics_io.log_tail`, which returns
        ``None`` when the log file could not be read (it is only a convenience).
        """
        return log_tail(log_path)

    def _classify(
        self,
        returncode: int,
        timed_out: bool,
        repo_dir: Path,
        metrics_filename: str,
        log_path: Path,
    ) -> ExperimentOutcome:
        """Turn a finished subprocess into an :class:`ExperimentOutcome`.

        Shared by both contracts: a wall-clock timeout or an OS kill
        (SIGKILL/SIGSEGV) is a resource rejection (``cap_exceeded=True``); a
        clean exit reads and returns the metrics (a missing/malformed file is an
        ordinary failure); any other non-zero exit is an ordinary failure. Every
        outcome carries the per-run log file path as ``artifact_ref`` and a short
        ``log_tail``.
        """
        log_ref = str(log_path)
        tail = self._log_tail(log_path)
        if timed_out:
            return ExperimentOutcome(
                status="failed", artifact_ref=log_ref, log_tail=tail, cap_exceeded=True
            )
        if returncode == 0:
            try:
                metrics = self._read_metrics(repo_dir, metrics_filename)
            except ValueError:
                return ExperimentOutcome(
                    status="failed", artifact_ref=log_ref, log_tail=tail, cap_exceeded=False
                )
            return ExperimentOutcome(
                metrics=metrics, status="succeeded", artifact_ref=log_ref, log_tail=tail
            )
        # A child killed by SIGKILL/SIGSEGV after breaching the address-space
        # ceiling is a resource rejection; any other non-zero exit is an ordinary
        # failure. On POSIX a signal death is reported as a negative return code.
        cap_exceeded = returncode in (-signal.SIGKILL, -signal.SIGSEGV)
        return ExperimentOutcome(
            status="failed", artifact_ref=log_ref, log_tail=tail, cap_exceeded=cap_exceeded
        )

    async def run_experiment(self, run: ExperimentRun, repo_dir: Path) -> ExperimentOutcome:
        """Execute ``run`` as a bounded subprocess in ``repo_dir``.

        Picks the contract per run: when ``run.run_spec`` is set the
        :class:`~app.models.RunSpec` ``setup``/``run`` shell lines are executed
        in order; otherwise the fixed default argv
        (``python experiment.py --experiment-id ... --variant ...``) runs with no
        shell. Either way the memory ceiling is applied in the child (POSIX), the
        run is bounded by the pool's wall-clock, and all stdout+stderr is written
        to a per-run log file under ``repo_dir``. On a clean exit the metrics file
        is read and returned as a ``succeeded`` outcome; a wall-clock self-timeout
        or a child killed by the OS (memory ceiling breach) is a resource
        rejection (``cap_exceeded=True``); any other non-zero exit, or a
        missing/malformed metrics file, is an ordinary ``failed`` outcome
        (``cap_exceeded=False``). The returned outcome carries the log file path
        as ``artifact_ref`` plus a short ``log_tail``.
        """
        if run.run_spec is not None:
            return await self._run_with_spec(RunSpec.model_validate(run.run_spec), repo_dir)
        return await self._run_default(run, repo_dir)

    async def _run_default(self, run: ExperimentRun, repo_dir: Path) -> ExperimentOutcome:
        """Run the fixed default argv contract (no shell) and classify the outcome.

        Unchanged in behaviour from the pool's original contract: builds
        ``python experiment.py --experiment-id <id> --variant <variant>`` from
        validated values, runs it with :func:`asyncio.create_subprocess_exec`
        (no shell, no injection surface), captures stdout+stderr into the per-run
        log file, and reads metrics from ``metrics_filename``.
        """
        argv = self._argv(str(run.experiment_id), run.variant)
        log_path = repo_dir / self.log_filename
        with log_path.open("w", encoding="utf-8") as log:
            process = await asyncio.create_subprocess_exec(
                *argv,
                cwd=str(repo_dir),
                stdout=log,
                stderr=asyncio.subprocess.STDOUT,
                preexec_fn=self._preexec_fn(),  # noqa: PLW1509 - bounded, trusted argv; child rlimits
            )
            timed_out = await self._await_bounded(process)
        returncode = -1 if process.returncode is None else process.returncode
        return self._classify(returncode, timed_out, repo_dir, self.metrics_filename, log_path)

    async def _run_with_spec(self, spec: RunSpec, repo_dir: Path) -> ExperimentOutcome:
        """Run the agent-owned :class:`~app.models.RunSpec` contract and classify it.

        Runs each ``setup`` line then each ``run`` line, in order, in ``repo_dir``
        through a shell (:func:`asyncio.create_subprocess_shell`, never as root),
        appending every command's stdout+stderr to the single per-run log file so
        the log accumulates the whole session. The first command to exit non-zero
        stops the sequence and is classified like any other non-zero exit (an
        ordinary failure, unless it was a timeout or OS kill which stay
        ``cap_exceeded``); when all commands succeed the metrics are read from
        ``spec.metrics_path``. The remaining wall-clock budget is shared across
        the commands so the whole session stays within the pool's bound.
        """
        log_path = repo_dir / self.log_filename
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self.wallclock_seconds
        # Open in write mode once so each run starts with a fresh log, then every
        # command appends to the same handle.
        with log_path.open("w", encoding="utf-8") as log:
            for command in (*spec.setup, *spec.run):
                remaining = deadline - loop.time()
                process = await asyncio.create_subprocess_shell(
                    command,
                    cwd=str(repo_dir),
                    stdout=log,
                    stderr=asyncio.subprocess.STDOUT,
                    preexec_fn=self._preexec_fn(),  # noqa: PLW1509 - trusted agent shell line; child rlimits
                )
                timed_out = await self._await_bounded(process, timeout=max(remaining, 0.0))
                returncode = -1 if process.returncode is None else process.returncode
                if timed_out or returncode != 0:
                    return self._classify(
                        returncode, timed_out, repo_dir, spec.metrics_path, log_path
                    )
        # Every setup+run command exited cleanly: classify the clean exit (0),
        # which reads and validates the metrics from the spec's metrics_path.
        return self._classify(0, False, repo_dir, spec.metrics_path, log_path)

    async def _await_bounded(
        self, process: asyncio.subprocess.Process, *, timeout: float | None = None
    ) -> bool:
        """Wait for ``process`` under the wall-clock bound; return whether it timed out.

        Waits up to ``timeout`` (defaulting to the pool's full wall-clock), and on
        a breach kills the process and reaps it so no child is left running.
        Returns ``True`` when the wall-clock fired, ``False`` on a normal exit.
        """
        try:
            await asyncio.wait_for(
                process.wait(), timeout=self.wallclock_seconds if timeout is None else timeout
            )
        except TimeoutError:
            process.kill()
            await process.wait()
            return True
        return False


__all__ = ["ResourceEnvelope", "SubprocessWorkerPool"]
