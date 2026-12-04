"""FastAPI application factory and startup wiring.

The app exposes every endpoint under the ``/api`` prefix (Req 7.1) by including
the concern-specific routers from :mod:`app.routes` with that prefix. A lifespan
handler validates ``DATABASE_URL`` via :func:`app.db.get_database_url` and the
JWT signing secret via :func:`app.security.get_jwt_secret` on startup, so the
Backend fails fast when either is missing or malformed (Req 6.1, 6.2, 6.3).
Engine construction stays lazy, so startup validation never opens a connection.
"""

import logging
import os
from collections.abc import AsyncGenerator
from contextlib import AsyncExitStack, asynccontextmanager
from pathlib import Path
from uuid import UUID

from fastapi import FastAPI

from app import db
from app.db import create_tables, get_database_url
from app.embeddings import HashingEmbeddingService, SemanticEdgeBuilder
from app.mcp_server import mcp
from app.models import Project
from app.pipeline.agent_runner import KiroCliAgentRunner
from app.pipeline.containers import WorkerPool
from app.pipeline.cpu_worker import ResourceEnvelope, SubprocessWorkerPool
from app.pipeline.providers import (
    use_agent_runner,
    use_edge_builder,
    use_embedding_service,
    use_experiment_queue,
    use_worker_pool,
)
from app.pipeline.queue import ExperimentQueue
from app.pipeline.recovery import recover_interrupted_work
from app.pipeline.skypilot_worker import SkyPilotWorkerPool
from app.routes import (
    auth,
    config,
    feed,
    health,
    internal,
    knowledge,
    me,
    projects,
    sessions,
    teams,
)
from app.routes.config import submissions_enabled
from app.security import get_jwt_secret

logger = logging.getLogger(__name__)

_WORKER_BACKEND_ENV = "WORKER_BACKEND"
_DEFAULT_WORKER_BACKEND = "subprocess"


PARALLEL_RUNS_ENV = "PAPERSTEIN_PARALLEL_RUNS"


def parallel_runs() -> int:
    """How many experiment runs may execute at once (``PAPERSTEIN_PARALLEL_RUNS``, default 1).

    Values above 1 are only allowed with the SkyPilot worker (each run gets its own
    cluster); the local subprocess worker shares one workspace and CPU node, so it
    stays serial.

    Raises:
        ValueError: when the variable is set but not a positive integer.
        RuntimeError: when it is above 1 and ``WORKER_BACKEND`` is not ``skypilot``.
    """
    raw = os.environ.get(PARALLEL_RUNS_ENV, "").strip()
    if not raw:
        return 1
    if not raw.isdigit() or int(raw) < 1:
        raise ValueError(f"{PARALLEL_RUNS_ENV}={raw!r} must be a positive integer")
    runs = int(raw)
    backend = os.environ.get(_WORKER_BACKEND_ENV) or _DEFAULT_WORKER_BACKEND
    if runs > 1 and backend != "skypilot":
        raise RuntimeError(
            f"{PARALLEL_RUNS_ENV}={runs} requires {_WORKER_BACKEND_ENV}=skypilot "
            f"(got {backend!r}); parallel runs are only supported with the SkyPilot worker"
        )
    return runs


def build_worker_pool() -> WorkerPool:
    """Return the :class:`~app.pipeline.containers.WorkerPool` named by ``WORKER_BACKEND``.

    The selector defaults to ``subprocess`` (the local, dependency-free
    :class:`~app.pipeline.cpu_worker.SubprocessWorkerPool`), so CI and local CPU
    development are completely unaffected and nothing changes unless a deployment
    opts in. ``skypilot`` registers the remote
    :class:`~app.pipeline.skypilot_worker.SkyPilotWorkerPool`, which reads its
    cluster/accelerator target from the environment
    (:meth:`~app.pipeline.skypilot_worker.SkyPilotConfig.from_env`). An unknown
    value fails fast at startup with a clear :class:`RuntimeError`, consistent
    with how :func:`app.db.get_database_url` and
    :func:`app.security.get_jwt_secret` reject bad config, rather than silently
    falling back to a pool the operator did not ask for. Both pools receive the
    envelope from :meth:`~app.pipeline.cpu_worker.ResourceEnvelope.from_env`
    (``PAPERSTEIN_RUN_*``); an invalid value raises :class:`ValueError` here too.
    """
    backend = os.environ.get(_WORKER_BACKEND_ENV) or _DEFAULT_WORKER_BACKEND
    if backend == "subprocess":
        return SubprocessWorkerPool(envelope=ResourceEnvelope.from_env())
    if backend == "skypilot":
        return SkyPilotWorkerPool(envelope=ResourceEnvelope.from_env())
    raise RuntimeError(
        f"Unknown {_WORKER_BACKEND_ENV}={backend!r}; expected 'subprocess' or 'skypilot'"
    )


_mcp_app = mcp.http_app(path="/")
"""The mounted MCP ASGI sub-app (streamable-HTTP transport at ``/mcp``).

Built once at import time so :func:`create_app` can mount it and
:func:`lifespan` can compose its lifespan. FastMCP's streamable-HTTP transport
starts a session manager in **its own** lifespan, so the composed app lifespan
must run ``_mcp_app.lifespan`` in addition to our startup, or tool calls over
the transport fail because the session manager never started."""


async def _record_transcript_path(project_id: UUID, transcript_path: Path) -> None:
    """Persist ``transcript_path`` on the Project (the real runner's callback).

    Opens its own session through the :func:`app.db.get_session_factory` seam
    (the runner runs outside any request) and stores the per-run transcript file
    path on the Project's ``transcript_path`` column, so the frontend can surface
    a live, watchable transcript. A ``project_id`` that no longer resolves is a
    no-op. This keeps the :class:`~app.pipeline.agent_runner.KiroCliAgentRunner`
    free of ORM/session concerns — it only calls this injected callback.
    """
    async with db.get_session_factory()() as session:
        project = await session.get(Project, project_id)
        if project is None:
            return
        project.transcript_path = str(transcript_path)
        session.add(project)
        await session.commit()


async def _recover_interrupted_work() -> None:
    """Fail the Projects and runs a previous backend process left in flight.

    Runs at startup before the queue starts; see :mod:`app.pipeline.recovery`.
    Logs a warning when it fails anything, so a restart's casualties are visible.
    """
    async with db.get_session_factory()() as session:
        runs, projects = await recover_interrupted_work(session)
    if runs or projects:
        logger.warning(
            "Startup recovery failed %d experiment run(s) and %d project(s) "
            "left in flight by a previous backend process",
            runs,
            projects,
        )


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None]:
    """Validate ``DATABASE_URL``, start the experiment queue, then run the app.

    Reading and validating the connection string here makes the Backend fail to
    start when ``DATABASE_URL`` is unset/empty or is not a Postgres URL (Req 6.1,
    6.2, 6.3); the raised :class:`RuntimeError` propagates out of startup. It then
    creates any missing tables via :func:`app.db.create_tables`. On a valid
    startup the in-process :class:`~app.pipeline.queue.ExperimentQueue` is
    constructed, its single consumer task started, and the queue registered
    through the provider seam so the internal route can enqueue onto it (Req
    13.1). The default Knowledge Base seams (the network-free hashing embedder
    and semantic edge builder) are registered too, since every project
    submission and KB add goes through them. The
    :class:`~app.pipeline.containers.WorkerPool` seam is registered from
    :func:`build_worker_pool`, selected by the ``WORKER_BACKEND`` env var
    (default ``subprocess`` — the bounded local CPU
    :class:`~app.pipeline.cpu_worker.SubprocessWorkerPool`; ``skypilot`` opts in
    to the remote :class:`~app.pipeline.skypilot_worker.SkyPilotWorkerPool`; an
    unknown value fails startup fast), so each experiment run executes on the
    chosen backend. The real
    :class:`~app.pipeline.agent_runner.KiroCliAgentRunner` is registered as the
    :class:`~app.pipeline.agent.AgentRunner` seam (wired to the transcript-path
    callback), so a submission launches the real headless Kiro CLI agent. The
    in-process MCP app's own lifespan is composed in alongside this startup (via
    an :class:`~contextlib.AsyncExitStack`), because FastMCP's streamable-HTTP
    transport starts its session manager in that lifespan; without entering it
    the mounted ``/mcp`` tools would have no running session manager to serve
    them. On shutdown the queue drains in-flight work and stops cleanly, every
    provider registration is restored, and the MCP app's lifespan is exited.
    """
    get_database_url()
    get_jwt_secret()
    submissions_enabled()  # fail fast on an unrecognised PAPERSTEIN_SUBMISSIONS_ENABLED
    workers = parallel_runs()  # fail fast on a bad value, before touching the database
    await create_tables()
    await _recover_interrupted_work()
    queue = ExperimentQueue(workers=workers)
    queue.start()
    restores = [
        use_experiment_queue(queue),
        use_embedding_service(HashingEmbeddingService()),
        use_edge_builder(SemanticEdgeBuilder()),
        use_worker_pool(build_worker_pool()),
        use_agent_runner(KiroCliAgentRunner(_record_transcript_path)),
    ]
    try:
        async with AsyncExitStack() as stack:
            # Compose the MCP app's lifespan so its streamable-HTTP session
            # manager starts and stops with ours (both must run).
            await stack.enter_async_context(_mcp_app.lifespan(app))
            yield
    finally:
        await queue.stop()
        for restore in reversed(restores):
            restore()


def create_app() -> FastAPI:
    """Build the FastAPI application with routers mounted under ``/api``."""
    app = FastAPI(title="Paperstein", lifespan=lifespan)
    app.include_router(health.router, prefix="/api")
    app.include_router(config.router, prefix="/api")
    app.include_router(auth.router, prefix="/api")
    app.include_router(me.router, prefix="/api")
    app.include_router(projects.router, prefix="/api")
    app.include_router(sessions.router, prefix="/api")
    app.include_router(teams.router, prefix="/api")
    app.include_router(feed.router, prefix="/api")
    app.include_router(knowledge.router, prefix="/api")
    app.include_router(internal.router, prefix="/api")
    app.mount("/mcp", _mcp_app)
    return app


app = create_app()
