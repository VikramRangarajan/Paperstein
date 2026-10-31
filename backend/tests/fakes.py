"""In-test fakes for the external-integration seams (Task 13.2).

These deterministic fakes satisfy the seam Protocols structurally (no
inheritance) and return canned data, so the pipeline and verification logic can
be tested without Docker, GitHub, or a model provider. They live in the test
support package so tests here — and the orchestrator tests in Task 15 — import
them and substitute them through :mod:`app.pipeline.providers`.

* :class:`FakeAgentRunner` returns a canned successful :class:`AgentResult`
  (analysis + repo URL + experiments + fix records) by default, and can be
  configured to simulate a capability-gap ``rejection_reason`` or an ``error``
  instead (Req 8.4, 8.8, 8.9).
* :class:`HangingAgentRunner` never returns (it awaits an Event that is never
  set), so a tiny agent-pipeline budget deterministically trips the
  orchestrator's end-to-end wall-clock timeout without real sleeping (Req 2.4).
* :class:`FakeContainerService` returns canned container results, including a
  cap-exceeded worker outcome (Req 8.5).
* :class:`FakeWorkerPool` returns canned :class:`ExperimentOutcome`\\ s,
  including a cap-exceeded one (Req 8.6, 13.4, 15.2).
"""

import asyncio
from pathlib import Path

from app.models import ExperimentRun
from app.pipeline.agent import (
    AgentContext,
    AgentResult,
    AnalysisResultInput,
    ExperimentSpec,
    FixRecordInput,
    RepositoryReferenceInput,
)
from app.pipeline.containers import ExperimentOutcome


def _canned_success() -> AgentResult:
    """Build the canned successful :class:`AgentResult` the fake returns.

    Carries a non-empty analysis, an acquired repo URL and source reference, one
    extracted experiment, and one reported fix record, so success-path tests
    exercise every field Req 8.8 requires.
    """
    return AgentResult(
        analysis=AnalysisResultInput(content={"title": "Demo paper", "experiments": 1}),
        repo_url="https://github.com/acme/demo",
        repository_reference=RepositoryReferenceInput(
            host_url="https://github.com", owner="acme", name="demo"
        ),
        experiments=[
            ExperimentSpec(
                name="baseline-accuracy",
                number=1,
                hyperparameters={"lr": 0.01},
                config_found=True,
            )
        ],
        fix_records=[
            FixRecordInput(category="dependencies", summary="Pinned numpy to a working version.")
        ],
    )


class FakeAgentRunner:
    """A canned :class:`~app.pipeline.agent.AgentRunner` for tests.

    Satisfies the :class:`~app.pipeline.agent.AgentRunner` Protocol structurally.
    By default :meth:`run` returns a successful :class:`AgentResult`; passing
    ``rejection_reason`` or ``error`` to the constructor makes it return the
    corresponding failure result instead (with no analysis, per Req 8.9).
    Every call appends its :class:`AgentContext` to :attr:`contexts` so a test
    can assert the seam was invoked exactly once with the expected inputs.
    """

    def __init__(self, rejection_reason: str | None = None, error: str | None = None) -> None:
        self.rejection_reason = rejection_reason
        self.error = error
        self.contexts: list[AgentContext] = []

    async def run(self, ctx: AgentContext) -> AgentResult:
        """Record ``ctx`` and return the configured canned result.

        Returns a rejection result when ``rejection_reason`` was configured, an
        error result when ``error`` was configured, else the canned success.
        A failure result carries no analysis so no partial
        :class:`~app.models.Analysis_Result` is implied (Req 8.9).
        """
        self.contexts.append(ctx)
        if self.rejection_reason is not None:
            return AgentResult(rejection_reason=self.rejection_reason)
        if self.error is not None:
            return AgentResult(error=self.error)
        return _canned_success()


class HangingAgentRunner:
    """An :class:`~app.pipeline.agent.AgentRunner` that never returns.

    Satisfies the :class:`~app.pipeline.agent.AgentRunner` Protocol structurally.
    :meth:`run` awaits an :class:`asyncio.Event` that is never set, so the call
    only ever completes by being cancelled. Paired with a tiny agent-pipeline
    budget this deterministically triggers the orchestrator's
    :class:`asyncio.wait_for` timeout (Req 2.4) without any real sleeping. The
    :attr:`cancelled` flag records whether the awaiting ``run`` was cancelled, so
    a test can assert the agent was torn down on timeout.
    """

    def __init__(self) -> None:
        self.contexts: list[AgentContext] = []
        self.cancelled = False

    async def run(self, ctx: AgentContext) -> AgentResult:
        """Record ``ctx`` and block on an Event that is never set.

        Awaiting the Event yields control so :class:`asyncio.wait_for` can fire
        its timeout and cancel this coroutine; the ``except`` records the
        cancellation and re-raises so cancellation still propagates.
        """
        self.contexts.append(ctx)
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            self.cancelled = True
            raise
        return _canned_success()  # pragma: no cover - the Event is never set


class FakeContainerService:
    """A canned :class:`~app.pipeline.containers.ContainerService` for tests.

    Satisfies the :class:`~app.pipeline.containers.ContainerService` Protocol
    structurally and performs no Docker work. :meth:`build_image` returns a fixed
    image id, :meth:`run_agent_container` returns the canned successful
    :class:`AgentResult`, :meth:`run_worker_container` returns a canned
    :class:`ExperimentOutcome` (a cap-exceeded one when constructed with
    ``cap_exceeded=True``), and :meth:`teardown` records the torn-down container
    id in :attr:`torn_down`.
    """

    def __init__(self, cap_exceeded: bool = False) -> None:
        self.cap_exceeded = cap_exceeded
        self.torn_down: list[str] = []

    async def build_image(self, context_dir: Path, tag: str) -> str:
        """Return a fixed fake image id for ``tag`` without building anything."""
        return f"fake-image:{tag}"

    async def run_agent_container(self, image: str, mount: Path, config: Path) -> AgentResult:
        """Return the canned successful :class:`AgentResult`."""
        return _canned_success()

    async def run_worker_container(
        self, image: str, cmd: list[str], mount: Path
    ) -> ExperimentOutcome:
        """Return a canned worker outcome, cap-exceeded when so configured."""
        if self.cap_exceeded:
            return ExperimentOutcome(status="failed", cap_exceeded=True)
        return ExperimentOutcome(
            metrics={"accuracy": 0.91}, status="succeeded", artifact_ref="artifacts/run.log"
        )

    async def teardown(self, container_id: str) -> None:
        """Record ``container_id`` as torn down."""
        self.torn_down.append(container_id)


class FakeWorkerPool:
    """A canned :class:`~app.pipeline.containers.WorkerPool` for tests.

    Satisfies the :class:`~app.pipeline.containers.WorkerPool` Protocol
    structurally. :meth:`run_experiment` returns a canned succeeded
    :class:`ExperimentOutcome`, or — when the pool was constructed with
    ``cap_exceeded=True`` — a cap-exceeded outcome marking a resource rejection
    (Req 13.4, 15.2). Each call appends its :class:`~app.models.ExperimentRun` to
    :attr:`runs` so a test can assert it was driven exactly once.
    """

    def __init__(self, cap_exceeded: bool = False) -> None:
        self.cap_exceeded = cap_exceeded
        self.runs: list[ExperimentRun] = []

    async def run_experiment(self, run: ExperimentRun, repo_dir: Path) -> ExperimentOutcome:
        """Record ``run`` and return the canned outcome for its variant."""
        self.runs.append(run)
        if self.cap_exceeded:
            return ExperimentOutcome(status="failed", cap_exceeded=True)
        return ExperimentOutcome(
            metrics={"accuracy": 0.90}, status="succeeded", artifact_ref="artifacts/exp.log"
        )
