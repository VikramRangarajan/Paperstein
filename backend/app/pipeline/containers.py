"""The container-runtime seams: :class:`ContainerService` and :class:`WorkerPool`.

The backend never touches Docker directly. It builds images and runs the agent
and worker containers *only* through the :class:`ContainerService` Protocol, and
executes each :class:`~app.models.ExperimentRun` *only* through the
:class:`WorkerPool` Protocol (Req 8.2). Keeping both behind structural Protocols
lets the real Docker implementations (Task 20) and the in-test fakes (Task 13.2)
satisfy the same contract without inheritance, so the orchestrator and queue are
tested deterministically without a Docker socket.

:class:`ExperimentOutcome` is the shared result of running one experiment: the
captured ``metrics`` map, a terminal :data:`RunStatus`, an ``artifact_ref``
pointing at the per-run stdout/stderr **log file** (a stored path or object
key, never inline log text), a short ``log_tail`` convenience string (the last
few lines of that file), and a ``cap_exceeded`` flag marking a resource
rejection (the per-experiment wall-clock cap or memory ceiling was breached). A
cap-exceeded outcome is how a worker signals that the Project should move to
``rejected`` — a capability gap, not a ``failed`` error (Req 13.4, 15.2). Full
logs are always files the caller can grep later; only a short tail travels
inline. This module defines only the Protocols and the shared type; concrete
Docker logic lives in Task 20.
"""

from pathlib import Path
from typing import Protocol, runtime_checkable

from pydantic import BaseModel

from app.models import ExperimentRun, RunStatus
from app.pipeline.agent import AgentResult


class ExperimentOutcome(BaseModel):
    """The result of running one :class:`~app.models.ExperimentRun`.

    ``metrics`` is the captured ``name -> value`` map (compared against the
    baseline by :func:`app.pipeline.verify.reproduced`), ``status`` is the
    terminal :data:`~app.models.RunStatus` the run reached, ``artifact_ref`` is
    an optional pointer to the per-run stdout/stderr **log file** (a stored path
    or object key), ``None`` when nothing was captured, and ``log_tail`` is a
    short convenience string holding the last few lines of that log file
    (``None`` when no log was captured). The full log is always a file the
    caller can grep later — only a short tail is carried inline here; log text
    is never stored in a database column.

    ``cap_exceeded`` marks a **resource rejection**: the run breached the
    per-experiment wall-clock cap or memory ceiling (Req 13.4, 15.2). It is a
    capability gap, not an error, so the orchestrator moves the Project to
    ``rejected`` (with a ``rejection_reason``) rather than ``failed``. A
    cap-exceeded outcome carries ``status == "failed"`` and typically no
    metrics; the ``cap_exceeded`` flag is what distinguishes it from an ordinary
    run failure.
    """

    metrics: dict[str, float] = {}
    status: RunStatus
    artifact_ref: str | None = None
    log_tail: str | None = None
    cap_exceeded: bool = False


@runtime_checkable
class ContainerService(Protocol):
    """The sole interface for building images and running containers (Req 8.2).

    Structural (``@runtime_checkable``) so the real Docker ``ContainerService``
    (Task 20) and the in-test fakes (Task 13.2) both satisfy it without
    inheritance. The backend performs *every* image build and container run
    through this Protocol and never drives the Docker socket elsewhere.
    """

    async def build_image(self, context_dir: Path, tag: str) -> str:
        """Build an image from ``context_dir`` tagged ``tag`` and return its id."""
        ...  # pragma: no cover

    async def run_agent_container(self, image: str, mount: Path, config: Path) -> AgentResult:
        """Run the agent container for ``image`` and return its parsed result.

        Mounts ``mount`` as the agent's working directory and ``config`` as its
        per-project agent config JSON, then parses the agent's structured output
        into an :class:`~app.pipeline.agent.AgentResult`.
        """
        ...  # pragma: no cover

    async def run_worker_container(
        self, image: str, cmd: list[str], mount: Path
    ) -> ExperimentOutcome:
        """Run one worker container executing ``cmd`` and return its outcome.

        Bounds the run by the per-experiment wall-clock cap and memory ceiling;
        a breach yields an :class:`ExperimentOutcome` with ``cap_exceeded`` set.
        """
        ...  # pragma: no cover

    async def teardown(self, container_id: str) -> None:
        """Tear down the container ``container_id`` (released in a ``finally``)."""
        ...  # pragma: no cover


@runtime_checkable
class WorkerPool(Protocol):
    """The sole interface for executing :class:`~app.models.ExperimentRun`\\ s.

    Structural (``@runtime_checkable``) so the real worker pool (Task 20) and the
    in-test fakes (Task 13.2) both satisfy it without inheritance. The serialized
    experiment queue (Task 14) drives one run at a time through this Protocol and
    never executes a run any other way (Req 8.2).
    """

    async def run_experiment(self, run: ExperimentRun, repo_dir: Path) -> ExperimentOutcome:
        """Execute ``run`` against the code in ``repo_dir`` and return its outcome.

        Returns an :class:`ExperimentOutcome` carrying the captured metrics,
        terminal status, and a reference to the per-run stdout/stderr log file
        (``artifact_ref``, with a short ``log_tail`` tail); a run that breaches
        the per-experiment cap returns an outcome with ``cap_exceeded`` set
        rather than raising (Req 13.4, 15.2).
        """
        ...  # pragma: no cover


__all__ = ["AgentResult", "ContainerService", "ExperimentOutcome", "WorkerPool"]
