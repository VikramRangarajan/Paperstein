"""Placeholder FastAPI application.

This is a trivial scaffold so the tooling gate (ruff, pyrefly, pytest with 100%
coverage) runs clean on an empty surface. Real routes, models, and services are
added in later tasks.
"""

from fastapi import FastAPI

app = FastAPI(title="Paperstein")


@app.get("/health")
async def health() -> dict[str, str]:
    """Return a simple liveness payload."""
    return {"status": "ok"}
