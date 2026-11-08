"""FastAPI application factory and startup wiring.

The app exposes every endpoint under the ``/api`` prefix (Req 7.1) by including
the concern-specific routers from :mod:`app.routes` with that prefix. A lifespan
handler validates ``DATABASE_URL`` via :func:`app.db.get_database_url` and the
JWT signing secret via :func:`app.security.get_jwt_secret` on startup, so the
Backend fails fast when either is missing or malformed (Req 6.1, 6.2, 6.3).
Engine construction stays lazy, so startup validation never opens a connection.
"""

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
from app.pipeline.cpu_worker import SubprocessWorkerPool
from app.pipeline.providers import (
    use_agent_runner,
    use_edge_builder,
    use_embedding_service,
    use_experiment_queue,
    use_worker_pool,
)
from app.pipeline.queue import ExperimentQueue
from app.routes import auth, feed, health, internal, knowledge, me, projects, sessions, teams
from app.security import get_jwt_secret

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
    submission and KB add goes through them. The default
    :class:`~app.pipeline.cpu_worker.SubprocessWorkerPool` is registered as the
    :class:`~app.pipeline.containers.WorkerPool` seam, so each experiment run
    executes as a bounded local CPU subprocess. The real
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
    await create_tables()
    queue = ExperimentQueue()
    queue.start()
    restores = [
        use_experiment_queue(queue),
        use_embedding_service(HashingEmbeddingService()),
        use_edge_builder(SemanticEdgeBuilder()),
        use_worker_pool(SubprocessWorkerPool()),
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
