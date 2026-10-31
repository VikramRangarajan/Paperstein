"""The substitution seam for the external-integration Protocols.

The orchestrator (Task 15) and the experiment queue (Task 14) never construct an
:class:`~app.pipeline.agent.AgentRunner`, :class:`~app.pipeline.containers.ContainerService`,
or :class:`~app.pipeline.containers.WorkerPool` directly. They obtain each one
through the provider functions here — :func:`get_agent_runner`,
:func:`get_container_service`, :func:`get_worker_pool` — which return whatever
instance is currently registered. This is the single point where a test
configuration substitutes a fake for every access to a seam (Req 8.4, 8.5, 8.6):
:func:`use_agent_runner` / :func:`use_container_service` / :func:`use_worker_pool`
register an override and return a zero-argument restore callback, and
:func:`reset_providers` clears all overrides.

The Knowledge Base seams (:class:`~app.embeddings.EmbeddingService` and
:class:`~app.embeddings.EdgeBuilder`) are registered through the same registry
(:func:`get_embedding_service` / :func:`get_edge_builder`,
:func:`use_embedding_service` / :func:`use_edge_builder`), so one
:func:`reset_providers` call clears every seam in test teardown.

No default implementation is wired yet: the real ``KiroCliAgentRunner`` and
Docker services are Task 20, so a provider with no registered override raises
:class:`LookupError`. Tests register a fake before driving the pipeline; the
orchestrator, once built, will register the real implementation at startup.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

from app.embeddings import EdgeBuilder, EmbeddingService
from app.pipeline.agent import AgentRunner
from app.pipeline.containers import ContainerService, WorkerPool

if TYPE_CHECKING:
    from app.pipeline.queue import ExperimentQueue

_agent_runner: AgentRunner | None = None
_container_service: ContainerService | None = None
_worker_pool: WorkerPool | None = None
_experiment_queue: ExperimentQueue | None = None
_embedding_service: EmbeddingService | None = None
_edge_builder: EdgeBuilder | None = None


def _require[SeamT](value: SeamT | None, name: str) -> SeamT:
    """Return ``value`` when a provider is registered, else raise ``LookupError``.

    Shared by the three getters so a missing registration fails with a clear,
    uniform message naming the unregistered seam rather than returning ``None``.
    """
    if value is None:
        raise LookupError(f"No {name} registered; register one via use_{name}().")
    return value


def get_agent_runner() -> AgentRunner:
    """Return the registered :class:`~app.pipeline.agent.AgentRunner`.

    Raises:
        LookupError: when no runner has been registered (Req 8.1, 8.4).
    """
    return _require(_agent_runner, "agent_runner")


def get_container_service() -> ContainerService:
    """Return the registered :class:`~app.pipeline.containers.ContainerService`.

    Raises:
        LookupError: when no service has been registered (Req 8.2, 8.5).
    """
    return _require(_container_service, "container_service")


def get_worker_pool() -> WorkerPool:
    """Return the registered :class:`~app.pipeline.containers.WorkerPool`.

    Raises:
        LookupError: when no pool has been registered (Req 8.2, 8.6).
    """
    return _require(_worker_pool, "worker_pool")


def get_experiment_queue() -> ExperimentQueue:
    """Return the registered :class:`~app.pipeline.queue.ExperimentQueue`.

    The queue is a stateful in-process singleton (a running consumer task), so
    unlike the other seams it is registered once at app startup by the lifespan
    (:func:`use_experiment_queue`) rather than reconstructed per access. Tests
    register a queue bound to a fake session factory before driving the internal
    route.

    Raises:
        LookupError: when no queue has been registered (Req 13.1).
    """
    return _require(_experiment_queue, "experiment_queue")


def get_embedding_service() -> EmbeddingService:
    """Return the registered :class:`~app.embeddings.EmbeddingService`.

    Raises:
        LookupError: when no service has been registered (Req 8.3, 8.7, 14.5).
    """
    return _require(_embedding_service, "embedding_service")


def get_edge_builder() -> EdgeBuilder:
    """Return the registered :class:`~app.embeddings.EdgeBuilder`.

    Raises:
        LookupError: when no builder has been registered (Req 8.3, 14.5).
    """
    return _require(_edge_builder, "edge_builder")


def use_agent_runner(runner: AgentRunner) -> Callable[[], None]:
    """Register ``runner`` as the active AgentRunner and return a restore callback.

    Calling the returned callback restores the previously registered runner, so
    a test can override the seam and undo the override in teardown (Req 8.4).
    """
    global _agent_runner
    previous = _agent_runner
    _agent_runner = runner

    def restore() -> None:
        global _agent_runner
        _agent_runner = previous

    return restore


def use_container_service(service: ContainerService) -> Callable[[], None]:
    """Register ``service`` as the active ContainerService; return a restore callback.

    Calling the returned callback restores the previously registered service
    (Req 8.5).
    """
    global _container_service
    previous = _container_service
    _container_service = service

    def restore() -> None:
        global _container_service
        _container_service = previous

    return restore


def use_worker_pool(pool: WorkerPool) -> Callable[[], None]:
    """Register ``pool`` as the active WorkerPool and return a restore callback.

    Calling the returned callback restores the previously registered pool
    (Req 8.6).
    """
    global _worker_pool
    previous = _worker_pool
    _worker_pool = pool

    def restore() -> None:
        global _worker_pool
        _worker_pool = previous

    return restore


def use_experiment_queue(queue: ExperimentQueue) -> Callable[[], None]:
    """Register ``queue`` as the active ExperimentQueue; return a restore callback.

    Calling the returned callback restores the previously registered queue, so
    the app lifespan can register the started queue on enter and clear it on
    exit, and a test can override it and undo the override in teardown (Req
    13.1).
    """
    global _experiment_queue
    previous = _experiment_queue
    _experiment_queue = queue

    def restore() -> None:
        global _experiment_queue
        _experiment_queue = previous

    return restore


def use_embedding_service(service: EmbeddingService) -> Callable[[], None]:
    """Register ``service`` as the active EmbeddingService; return a restore callback.

    Calling the returned callback restores the previously registered service, so
    a test can override the seam and undo the override in teardown (Req 8.3,
    8.7, 14.5).
    """
    global _embedding_service
    previous = _embedding_service
    _embedding_service = service

    def restore() -> None:
        global _embedding_service
        _embedding_service = previous

    return restore


def use_edge_builder(builder: EdgeBuilder) -> Callable[[], None]:
    """Register ``builder`` as the active EdgeBuilder and return a restore callback.

    Calling the returned callback restores the previously registered builder, so
    a test can override the seam and undo the override in teardown (Req 8.3,
    14.5).
    """
    global _edge_builder
    previous = _edge_builder
    _edge_builder = builder

    def restore() -> None:
        global _edge_builder
        _edge_builder = previous

    return restore


def reset_providers() -> None:
    """Clear every registered provider back to the unregistered state.

    After this call each getter raises :class:`LookupError` again. Useful as a
    test-teardown reset so overrides never leak between tests.
    """
    global _agent_runner, _container_service, _worker_pool, _experiment_queue
    global _embedding_service, _edge_builder
    _agent_runner = None
    _container_service = None
    _worker_pool = None
    _experiment_queue = None
    _embedding_service = None
    _edge_builder = None
