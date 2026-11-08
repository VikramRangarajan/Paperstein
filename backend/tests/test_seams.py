"""Tests for the external-integration seams: Protocols, fakes, and providers.

These tests never open a live database or touch Docker/GitHub. They assert that
the in-test fakes (:mod:`tests.fakes`) satisfy the seam Protocols
(:class:`~app.pipeline.agent.AgentRunner`,
:class:`~app.pipeline.containers.ContainerService`,
:class:`~app.pipeline.containers.WorkerPool`) via ``isinstance`` against the
``@runtime_checkable`` Protocols and structural calls, drive the agent's
success / rejection / error outcomes and the cap-exceeded
:class:`~app.pipeline.containers.ExperimentOutcome`, and exercise the
substitution seam in :mod:`app.pipeline.providers` (override + restore + the
unregistered :class:`LookupError`).
"""

from collections.abc import Iterator
from pathlib import Path
from uuid import UUID

import pytest

from app.models import ExperimentRun
from app.pipeline import providers
from app.pipeline.agent import (
    AgentContext,
    AgentResult,
    AgentRunner,
    AnalysisResultInput,
    ExperimentSpec,
    FixRecordInput,
    RepositoryReferenceInput,
)
from app.pipeline.containers import ContainerService, ExperimentOutcome, WorkerPool
from tests.fakes import FakeAgentRunner, FakeContainerService, FakeWorkerPool


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture(autouse=True)
def _clean_providers() -> Iterator[None]:
    """Reset the provider registry before and after every test."""
    providers.reset_providers()
    yield
    providers.reset_providers()


def _context() -> AgentContext:
    """Build a minimal :class:`AgentContext` for driving a fake runner."""
    return AgentContext(
        project_id=UUID(int=1),
        paper_source_ref="https://example.com/paper",
        agent_token="tok-123",
        mount_path="/work",
    )


# --- Protocol conformance ---------------------------------------------------


def test_fakes_satisfy_their_protocols() -> None:
    assert isinstance(FakeAgentRunner(), AgentRunner)
    assert isinstance(FakeContainerService(), ContainerService)
    assert isinstance(FakeWorkerPool(), WorkerPool)


# --- AgentRunner outcomes ---------------------------------------------------


@pytest.mark.anyio
async def test_fake_agent_runner_success_path() -> None:
    runner = FakeAgentRunner()
    ctx = _context()

    result = await runner.run(ctx)

    # The seam was invoked exactly once with the given context.
    assert runner.contexts == [ctx]
    # Success carries a full structured result and no failure markers (Req 8.8).
    assert result.succeeded() is True
    assert result.analysis is not None
    assert result.analysis.content["title"] == "Demo paper"
    assert result.repo_url == "https://github.com/acme/demo"
    assert result.repository_reference is not None
    assert result.repository_reference.owner == "acme"
    assert [exp.name for exp in result.experiments] == ["baseline-accuracy"]
    assert result.experiments[0].config_found is True
    assert [fix.category for fix in result.fix_records] == ["dependencies"]
    assert result.rejection_reason is None
    assert result.error is None


@pytest.mark.anyio
async def test_fake_agent_runner_rejection_path() -> None:
    runner = FakeAgentRunner(rejection_reason="Requires a GPU unavailable in the demo")

    result = await runner.run(_context())

    # A capability gap: no partial analysis is produced (Req 8.9).
    assert result.succeeded() is False
    assert result.rejection_reason == "Requires a GPU unavailable in the demo"
    assert result.analysis is None
    assert result.error is None
    assert result.experiments == []
    assert result.fix_records == []


@pytest.mark.anyio
async def test_fake_agent_runner_error_path() -> None:
    runner = FakeAgentRunner(error="Agent crashed while cloning")

    result = await runner.run(_context())

    # A hard error: no partial analysis is produced (Req 8.9).
    assert result.succeeded() is False
    assert result.error == "Agent crashed while cloning"
    assert result.analysis is None
    assert result.rejection_reason is None


def test_agent_result_valid_success_constructs() -> None:
    result = AgentResult(
        analysis=AnalysisResultInput(content={}),
        repo_url="https://github.com/acme/demo",
    )
    assert result.succeeded() is True


def test_agent_result_valid_rejection_constructs() -> None:
    result = AgentResult(rejection_reason="Requires a GPU unavailable in the demo")
    assert result.succeeded() is False
    assert result.analysis is None
    assert result.repo_url is None


def test_agent_result_valid_error_constructs() -> None:
    result = AgentResult(error="Agent crashed while cloning")
    assert result.succeeded() is False
    assert result.analysis is None
    assert result.repo_url is None


def test_agent_result_rejects_both_failure_markers() -> None:
    # A result is at most one kind of failure.
    with pytest.raises(ValueError, match="both rejection_reason and error"):
        AgentResult(rejection_reason="gpu", error="boom")


def test_agent_result_rejects_failure_carrying_partial_analysis() -> None:
    # A failure must carry no partial success data (Req 8.9).
    with pytest.raises(ValueError, match="no partial success data"):
        AgentResult(
            rejection_reason="gpu",
            analysis=AnalysisResultInput(content={}),
        )


def test_agent_result_rejects_error_carrying_repo_url() -> None:
    with pytest.raises(ValueError, match="no partial success data"):
        AgentResult(error="boom", repo_url="https://github.com/acme/demo")


def test_agent_result_rejects_failure_carrying_repository_reference() -> None:
    with pytest.raises(ValueError, match="no partial success data"):
        AgentResult(
            rejection_reason="gpu",
            repository_reference=RepositoryReferenceInput(
                host_url="https://github.com", owner="acme", name="demo"
            ),
        )


def test_agent_result_rejects_failure_carrying_experiments() -> None:
    with pytest.raises(ValueError, match="no partial success data"):
        AgentResult(
            error="boom",
            experiments=[ExperimentSpec(name="exp", number=1)],
        )


def test_agent_result_rejects_failure_carrying_fix_records() -> None:
    with pytest.raises(ValueError, match="no partial success data"):
        AgentResult(
            rejection_reason="gpu",
            fix_records=[FixRecordInput(category="dependencies", summary="pinned numpy")],
        )


def test_agent_result_rejects_all_none_non_failure() -> None:
    # Not a failure, but missing analysis/repo_url is not a well-formed success.
    with pytest.raises(ValueError, match="must set both analysis and repo_url"):
        AgentResult()


def test_agent_result_rejects_success_missing_repo_url() -> None:
    with pytest.raises(ValueError, match="must set both analysis and repo_url"):
        AgentResult(analysis=AnalysisResultInput(content={}))


def test_agent_result_rejects_success_missing_analysis() -> None:
    with pytest.raises(ValueError, match="must set both analysis and repo_url"):
        AgentResult(repo_url="https://github.com/acme/demo")


# --- ContainerService -------------------------------------------------------


@pytest.mark.anyio
async def test_fake_container_service_operations() -> None:
    service = FakeContainerService()

    image = await service.build_image(Path("/ctx"), "demo")
    assert image == "fake-image:demo"

    agent_result = await service.run_agent_container(image, Path("/mount"), Path("/cfg.json"))
    assert agent_result.succeeded() is True

    outcome = await service.run_worker_container(image, ["python", "run.py"], Path("/mount"))
    assert outcome.status == "succeeded"
    assert outcome.cap_exceeded is False
    assert outcome.metrics == {"accuracy": 0.91}
    assert outcome.artifact_ref == "artifacts/run.log"
    assert outcome.log_tail == "run complete\n"

    await service.teardown("container-xyz")
    assert service.torn_down == ["container-xyz"]


@pytest.mark.anyio
async def test_fake_container_service_cap_exceeded_worker() -> None:
    service = FakeContainerService(cap_exceeded=True)

    outcome = await service.run_worker_container("img", ["python", "run.py"], Path("/mount"))

    # A resource rejection, not an error: cap_exceeded marks it (Req 13.4, 15.2).
    assert outcome.cap_exceeded is True
    assert outcome.status == "failed"
    assert outcome.metrics == {}


# --- WorkerPool -------------------------------------------------------------


def _run() -> ExperimentRun:
    """Build a minimal baseline :class:`ExperimentRun` to drive the pool."""
    return ExperimentRun(experiment_id=UUID(int=7), variant="baseline")


@pytest.mark.anyio
async def test_fake_worker_pool_success() -> None:
    pool = FakeWorkerPool()
    run = _run()

    outcome = await pool.run_experiment(run, Path("/repo"))

    assert pool.runs == [run]
    assert outcome.status == "succeeded"
    assert outcome.cap_exceeded is False
    assert outcome.metrics == {"accuracy": 0.90}
    assert outcome.artifact_ref == "artifacts/exp.log"
    assert outcome.log_tail == "run complete\n"


@pytest.mark.anyio
async def test_fake_worker_pool_cap_exceeded() -> None:
    pool = FakeWorkerPool(cap_exceeded=True)
    run = _run()

    outcome = await pool.run_experiment(run, Path("/repo"))

    assert pool.runs == [run]
    assert outcome.cap_exceeded is True
    assert outcome.status == "failed"


def test_experiment_outcome_defaults() -> None:
    outcome = ExperimentOutcome(status="succeeded")
    assert outcome.metrics == {}
    assert outcome.artifact_ref is None
    assert outcome.log_tail is None
    assert outcome.cap_exceeded is False


# --- Provider substitution seam ---------------------------------------------


def test_providers_raise_when_unregistered() -> None:
    with pytest.raises(LookupError, match="agent_runner"):
        providers.get_agent_runner()
    with pytest.raises(LookupError, match="container_service"):
        providers.get_container_service()
    with pytest.raises(LookupError, match="worker_pool"):
        providers.get_worker_pool()


def test_use_agent_runner_overrides_and_restores() -> None:
    fake = FakeAgentRunner()
    restore = providers.use_agent_runner(fake)
    assert providers.get_agent_runner() is fake
    restore()
    # Restored to the prior (unregistered) state.
    with pytest.raises(LookupError):
        providers.get_agent_runner()


def test_use_container_service_overrides_and_restores() -> None:
    fake = FakeContainerService()
    restore = providers.use_container_service(fake)
    assert providers.get_container_service() is fake
    restore()
    with pytest.raises(LookupError):
        providers.get_container_service()


def test_use_worker_pool_overrides_and_restores() -> None:
    fake = FakeWorkerPool()
    restore = providers.use_worker_pool(fake)
    assert providers.get_worker_pool() is fake
    restore()
    with pytest.raises(LookupError):
        providers.get_worker_pool()


def test_nested_override_restores_previous_not_unregistered() -> None:
    first = FakeWorkerPool()
    second = FakeWorkerPool()
    restore_first = providers.use_worker_pool(first)
    restore_second = providers.use_worker_pool(second)
    assert providers.get_worker_pool() is second
    restore_second()
    # Restores the first override, not the unregistered state.
    assert providers.get_worker_pool() is first
    restore_first()
    with pytest.raises(LookupError):
        providers.get_worker_pool()


def test_reset_providers_clears_all_overrides() -> None:
    providers.use_agent_runner(FakeAgentRunner())
    providers.use_container_service(FakeContainerService())
    providers.use_worker_pool(FakeWorkerPool())

    providers.reset_providers()

    for getter in (
        providers.get_agent_runner,
        providers.get_container_service,
        providers.get_worker_pool,
    ):
        with pytest.raises(LookupError):
            getter()
