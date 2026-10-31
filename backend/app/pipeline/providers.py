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

No default implementation is wired yet: the real ``KiroCliAgentRunner`` and
Docker services are Task 20, so a provider with no registered override raises
:class:`LookupError`. Tests register a fake before driving the pipeline; the
orchestrator, once built, will register the real implementation at startup.
"""

from collections.abc import Callable

from app.pipeline.agent import AgentRunner
from app.pipeline.containers import ContainerService, WorkerPool

_agent_runner: AgentRunner | None = None
_container_service: ContainerService | None = None
_worker_pool: WorkerPool | None = None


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


def reset_providers() -> None:
    """Clear every registered provider back to the unregistered state.

    After this call each getter raises :class:`LookupError` again. Useful as a
    test-teardown reset so overrides never leak between tests.
    """
    global _agent_runner, _container_service, _worker_pool
    _agent_runner = None
    _container_service = None
    _worker_pool = None
