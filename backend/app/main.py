"""FastAPI application factory and startup wiring.

The app exposes every endpoint under the ``/api`` prefix (Req 7.1) by including
the concern-specific routers from :mod:`app.routes` with that prefix. A lifespan
handler validates ``DATABASE_URL`` via :func:`app.db.get_database_url` and the
JWT signing secret via :func:`app.security.get_jwt_secret` on startup, so the
Backend fails fast when either is missing or malformed (Req 6.1, 6.2, 6.3).
Engine construction stays lazy, so startup validation never opens a connection.
"""

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.db import create_tables, get_database_url
from app.embeddings import HashingEmbeddingService, SemanticEdgeBuilder
from app.pipeline.cpu_worker import SubprocessWorkerPool
from app.pipeline.providers import (
    use_edge_builder,
    use_embedding_service,
    use_experiment_queue,
    use_worker_pool,
)
from app.pipeline.queue import ExperimentQueue
from app.routes import auth, feed, health, internal, knowledge, me, projects, sessions, teams
from app.security import get_jwt_secret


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
    executes as a bounded local CPU subprocess. On shutdown the queue drains
    in-flight work and stops cleanly, and every provider registration is
    restored.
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
    ]
    try:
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
    return app


app = create_app()
