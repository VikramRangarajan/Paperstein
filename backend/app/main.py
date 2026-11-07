"""FastAPI application factory and startup wiring.

The app exposes every endpoint under the ``/api`` prefix (Req 7.1) by including
the concern-specific routers from :mod:`app.routes` with that prefix. A lifespan
handler validates ``DATABASE_URL`` on startup via :func:`app.db.get_database_url`
so the Backend fails fast with ``"DATABASE_URL required"`` / the Postgres-required
message when the connection string is missing or malformed (Req 6.1, 6.2, 6.3).
Engine construction stays lazy, so startup validation never opens a connection.
"""

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.db import create_tables, get_database_url
from app.pipeline.providers import use_experiment_queue
from app.pipeline.queue import ExperimentQueue
from app.routes import feed, health, internal, knowledge, projects, sessions, teams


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
    13.1). On shutdown the queue drains in-flight work and stops cleanly, and the
    provider registration is restored.
    """
    get_database_url()
    await create_tables()
    queue = ExperimentQueue()
    queue.start()
    restore = use_experiment_queue(queue)
    try:
        yield
    finally:
        await queue.stop()
        restore()


def create_app() -> FastAPI:
    """Build the FastAPI application with routers mounted under ``/api``."""
    app = FastAPI(title="Paperstein", lifespan=lifespan)
    app.include_router(health.router, prefix="/api")
    app.include_router(projects.router, prefix="/api")
    app.include_router(sessions.router, prefix="/api")
    app.include_router(teams.router, prefix="/api")
    app.include_router(feed.router, prefix="/api")
    app.include_router(knowledge.router, prefix="/api")
    app.include_router(internal.router, prefix="/api")
    return app


app = create_app()
