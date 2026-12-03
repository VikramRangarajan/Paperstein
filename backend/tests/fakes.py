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
* :class:`FakeWorkerPool` returns canned :class:`ExperimentOutcome`\\ s (with a
  short ``log_tail``), including a cap-exceeded one (Req 8.6, 13.4, 15.2).
* :class:`FakeEmbeddingService` returns a deterministic fixed-width vector
  derived from the text, so semantic-search tests need no model provider and no
  pgvector (Req 8.3, 8.7, 14.5).
* :class:`FakeEdgeBuilder` returns a controllable, preconfigured list of
  :class:`~app.models.KB_Edge`\\ s so KB-add / ranking tests assert the exact
  edges produced (Req 14.5).
"""

import asyncio
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any
from uuid import UUID

from app.models import ExperimentRun, KB_Edge, KB_Node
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
            metrics={"accuracy": 0.91},
            status="succeeded",
            artifact_ref="artifacts/run.log",
            log_tail="run complete\n",
        )

    async def teardown(self, container_id: str) -> None:
        """Record ``container_id`` as torn down."""
        self.torn_down.append(container_id)


_DEFAULT_BASELINE_METRICS: dict[str, float] = {"accuracy": 0.90}
"""The canned baseline metrics the default (unconfigured) pool returns.

A ``fixed`` run returns this same map by default, so the default pool always
reproduces within tolerance — the historical behaviour relied on by the existing
success-path callers (``test_queue.py`` / ``test_seams.py`` / the completed
E2E)."""


class FakeWorkerPool:
    """A canned :class:`~app.pipeline.containers.WorkerPool` for tests.

    Satisfies the :class:`~app.pipeline.containers.WorkerPool` Protocol
    structurally. :meth:`run_experiment` returns a canned succeeded
    :class:`ExperimentOutcome`, or — when the pool was constructed with
    ``cap_exceeded=True`` — a cap-exceeded outcome marking a resource rejection
    (Req 13.4, 15.2). Each call appends its :class:`~app.models.ExperimentRun` to
    :attr:`runs` so a test can assert it was driven exactly once.

    By default the pool is **metric-blind**: every run (``baseline`` or
    ``fixed``) returns the same canned ``{"accuracy": 0.90}`` map, so a fixed run
    always reproduces its baseline within tolerance. That default is what the
    existing success-path callers rely on and it is preserved exactly.

    For tests that must stress the verify gate with a *genuine* mismatch, the
    pool can optionally be configured to return **differing per-variant metrics**
    — modelled on the orchestrator unit test's ``_VerifyWorkerPool`` fidelity
    reference — without changing the default behaviour:

    * ``baseline_metrics`` overrides the metric map every ``baseline`` run
      returns (default :data:`_DEFAULT_BASELINE_METRICS`).
    * ``fixed_metrics`` is a per-experiment *sequence* of metric maps returned to
      successive ``fixed`` runs **of the same experiment**: the first fixed run
      of an experiment gets entry 0, its first re-run (verify retry) gets entry
      1, and so on. Once an experiment's sequence is exhausted the final entry is
      reused, modelling a retry budget that never reproduces. When
      ``fixed_metrics`` is not given, a ``fixed`` run falls back to
      ``baseline_metrics`` (the metric-blind default), so an unconfigured or
      baseline-only pool still reproduces.

    ``variants`` records every run's variant in order so a test can assert
    exactly which runs (and how many fixed re-runs) executed.
    """

    def __init__(
        self,
        cap_exceeded: bool = False,
        *,
        baseline_metrics: Mapping[str, float] | None = None,
        fixed_metrics: Sequence[Mapping[str, float]] | None = None,
    ) -> None:
        self.cap_exceeded = cap_exceeded
        self._baseline_metrics: dict[str, float] = (
            dict(baseline_metrics)
            if baseline_metrics is not None
            else dict(_DEFAULT_BASELINE_METRICS)
        )
        self._fixed_metrics: list[dict[str, float]] | None = (
            [dict(metrics) for metrics in fixed_metrics] if fixed_metrics is not None else None
        )
        self._fixed_runs_per_experiment: dict[UUID, int] = {}
        self.runs: list[ExperimentRun] = []
        self.variants: list[str] = []
        self.repo_dirs: list[Path] = []

    def _metrics_for(self, run: ExperimentRun) -> dict[str, float]:
        """Return the metric map this pool reports for ``run`` by variant.

        ``baseline`` runs return ``baseline_metrics``. ``fixed`` runs return the
        next entry of ``fixed_metrics`` for their experiment (clamped to the last
        entry once exhausted), falling back to ``baseline_metrics`` when
        ``fixed_metrics`` was not configured — the metric-blind default that
        always reproduces.
        """
        if run.variant == "baseline" or self._fixed_metrics is None:
            return dict(self._baseline_metrics)
        seen = self._fixed_runs_per_experiment.get(run.experiment_id, 0)
        self._fixed_runs_per_experiment[run.experiment_id] = seen + 1
        return dict(self._fixed_metrics[min(seen, len(self._fixed_metrics) - 1)])

    async def run_experiment(self, run: ExperimentRun, repo_dir: Path) -> ExperimentOutcome:
        """Record ``run`` and return the canned outcome for its variant."""
        self.runs.append(run)
        self.variants.append(run.variant)
        self.repo_dirs.append(repo_dir)
        if self.cap_exceeded:
            return ExperimentOutcome(status="failed", cap_exceeded=True)
        return ExperimentOutcome(
            metrics=self._metrics_for(run),
            status="succeeded",
            artifact_ref="artifacts/exp.log",
            log_tail="run complete\n",
        )


class FakeEmbeddingService:
    """A deterministic :class:`~app.embeddings.EmbeddingService` for tests.

    Satisfies the :class:`~app.embeddings.EmbeddingService` Protocol structurally
    and performs no network work. :meth:`embed` returns a fixed-width vector
    derived solely from the text's characters, so the same text always yields the
    same vector (and different texts generally differ). Every call appends its
    ``text`` to :attr:`texts` so a test can assert the seam was invoked with the
    expected inputs.
    """

    def __init__(self, dim: int = 8) -> None:
        self.dim = dim
        self.texts: list[str] = []

    async def embed(self, text: str) -> list[float]:
        """Return a deterministic fixed-width vector derived from ``text``."""
        self.texts.append(text)
        vector = [0.0] * self.dim
        for index, char in enumerate(text):
            vector[index % self.dim] += float(ord(char))
        return vector


class FakeEdgeBuilder:
    """A canned :class:`~app.embeddings.EdgeBuilder` for tests.

    Satisfies the :class:`~app.embeddings.EdgeBuilder` Protocol structurally and
    derives nothing: :meth:`candidate_edges` returns the exact ``edges`` list the
    constructor was given (empty by default), so a test controls precisely which
    author/keyword/semantic :class:`~app.models.KB_Edge`\\ s the KB-add path
    persists. Each call records its ``(node, existing)`` arguments in
    :attr:`calls` so a test can assert the seam was driven with the expected
    nodes.
    """

    def __init__(self, edges: list[KB_Edge] | None = None) -> None:
        self.edges: list[KB_Edge] = edges if edges is not None else []
        self.calls: list[tuple[KB_Node, list[KB_Node]]] = []

    async def candidate_edges(self, node: KB_Node, existing: list[KB_Node]) -> list[KB_Edge]:
        """Record the call and return the preconfigured canned edges."""
        self.calls.append((node, existing))
        return list(self.edges)


class MCPDrivingAgentRunner:
    """A fake agent that drives the REAL MCP tools, as the real Kiro agent would.

    Satisfies the :class:`~app.pipeline.agent.AgentRunner` Protocol structurally.
    Where :class:`FakeAgentRunner` returns a canned :class:`AgentResult` that the
    *old* orchestrator persisted, this runner fakes the agent's **decisions**
    while exercising the agent's real **mechanics**: it calls the in-process MCP
    tools (:mod:`app.mcp_server`) exactly as the headless agent does — report an
    analysis, declare an experiment, submit a baseline and a fixed run against the
    real :class:`~app.pipeline.queue.ExperimentQueue` + worker pool, read their
    results back, record a fix, and finally write the report that drives the
    Project terminal. So the e2e flow stays "submit → launcher launches the agent
    → agent drives the pipeline via MCP → terminal + persisted Report", with only
    the agent's judgement faked.

    The runner is configured with the terminal verdict to report:

    * default (no args): declare one ``config_found`` experiment, run a baseline
      and a fixed variant, and write a **completed** report listing the
      experiment as reproduced when the fixed run's metrics matched the baseline
      (within the default tolerance), else as not-reproduced — exactly what the
      real agent would decide from the metrics it read.
    * ``rejected_for_resources`` / ``rejection_reason``: skip experiments and
      write a **rejected** report (a capability gap decided up front).
    * ``workspace_setup``: called with the per-project workspace path before the
      agent starts driving MCP (stands in for the real agent cloning the repo
      into its workspace, where the worker then runs the workload).
    * ``run_spec_factory``: when given, each submitted run carries the produced
      :class:`~app.models.RunSpec` so the real worker executes an actual
      ``setup``/``run`` shell workload (used by the CPU e2e); otherwise runs use
      the default experiment contract.

    Because ``submit_experiment`` enqueues onto the real queue and returns before
    the run executes, the runner awaits the registered queue's
    :meth:`~app.pipeline.queue.ExperimentQueue.join` before reading each run's
    result, mirroring how the real agent polls ``get_experiment_result`` until a
    run finishes. When a run tripped the per-experiment cap the queue itself may
    have already driven the Project to ``rejected``; the runner's final
    ``write_report`` tolerates that (it catches the illegal-transition tool error)
    so the queue's safety-net terminalization wins, exactly as it would in
    production.
    """

    def __init__(
        self,
        *,
        rejected_for_resources: bool = False,
        rejection_reason: str | None = None,
        rtol: float = 0.02,
        run_spec_factory: Callable[[], object] | None = None,
        workspace_setup: Callable[[Path], None] | None = None,
    ) -> None:
        self._workspace_setup = workspace_setup
        self.rejected_for_resources = rejected_for_resources
        self.rejection_reason = rejection_reason
        self.rtol = rtol
        self._run_spec_factory = run_spec_factory
        self.contexts: list[AgentContext] = []

    async def run(self, ctx: AgentContext) -> AgentResult:
        """Drive the MCP tools for ``ctx`` and return a minimal result sentinel."""
        if self._workspace_setup is not None:
            # Stands in for the agent cloning the repo into its workspace.
            self._workspace_setup(Path(ctx.mount_path))
        # Imported lazily so the fakes module does not import app internals at
        # module load (keeps it importable in isolation).
        from app.mcp_server import (
            declare_experiment,
            get_experiment_result,
            record_fix,
            set_activity,
            submit_experiment,
            write_analysis,
            write_report,
        )
        from app.pipeline.verify import reproduced

        self.contexts.append(ctx)
        token = ctx.agent_token
        project_id = ctx.project_id

        await set_activity(agent_token=token, project_id=project_id, activity="analyzing paper")
        await write_analysis(
            agent_token=token, project_id=project_id, content={"title": "Demo paper"}
        )

        if self.rejected_for_resources:
            await write_report(
                agent_token=token,
                project_id=project_id,
                reproduced=[],
                not_reproduced=[],
                summary="Rejected for lack of compute.",
                rejected_for_resources=True,
                rejection_reason=self.rejection_reason,
            )
            return _sentinel_result()

        experiment_id = await declare_experiment(
            agent_token=token,
            project_id=project_id,
            name="baseline-accuracy",
            number=1,
            hyperparameters={"lr": 0.01},
            config_found=True,
        )
        await record_fix(
            agent_token=token,
            project_id=project_id,
            category="dependencies",
            summary="Pinned numpy to a working version.",
        )

        baseline = await self._run_variant(
            submit_experiment, get_experiment_result, token, project_id, experiment_id, "baseline"
        )
        fixed = await self._run_variant(
            submit_experiment, get_experiment_result, token, project_id, experiment_id, "fixed"
        )

        reproduced_now = reproduced(fixed["metrics"], baseline["metrics"], self.rtol)
        try:
            await write_report(
                agent_token=token,
                project_id=project_id,
                reproduced=[experiment_id] if reproduced_now else [],
                not_reproduced=[] if reproduced_now else [experiment_id],
                summary="Reproduction run complete.",
            )
        except Exception:  # noqa: BLE001 - the queue may have already terminalized the Project
            # A per-experiment cap breach drives the Project ``running → rejected``
            # from the queue consumer before the agent reports; the agent's
            # write_report then hits an illegal transition out of that terminal.
            # Tolerate it so the queue's safety-net rejection stands.
            pass
        return _sentinel_result()

    async def _run_variant(
        self,
        submit_experiment: object,
        get_experiment_result: object,
        token: str,
        project_id: UUID,
        experiment_id: UUID,
        variant: str,
    ) -> dict[str, Any]:
        """Submit one run of ``variant``, wait for the queue, and read its result."""
        from app.pipeline.providers import get_experiment_queue

        kwargs: dict[str, object] = {
            "agent_token": token,
            "project_id": project_id,
            "experiment_id": experiment_id,
            "variant": variant,
            "setup": [],
            "run": ["python experiment.py"],
            "metrics_path": "metrics.json",
        }
        if self._run_spec_factory is not None:
            spec = self._run_spec_factory()
            kwargs["setup"] = spec.setup  # type: ignore[attr-defined]
            kwargs["run"] = spec.run  # type: ignore[attr-defined]
            kwargs["metrics_path"] = spec.metrics_path  # type: ignore[attr-defined]
        run_id = await submit_experiment(**kwargs)  # type: ignore[operator]
        await get_experiment_queue().join()
        result: dict[str, Any] = await get_experiment_result(  # type: ignore[operator]
            agent_token=token, project_id=project_id, run_id=run_id
        )
        return result


def _sentinel_result() -> AgentResult:
    """A minimal valid :class:`AgentResult` the launcher ignores (agent drives MCP)."""
    return AgentResult(analysis=AnalysisResultInput(content={}), repo_url="mcp://agent-reported")
