"""Health-check route.

``GET /api/health`` runs a trivial ``SELECT 1`` against Postgres through the
:func:`app.db.get_session` dependency to prove the Database connection is
reachable. A reachable Database yields ``200`` (Req 7.4); an unreachable one
yields ``503`` with a descriptive message (Req 7.5). The query is intentionally
minimal so the check returns well within the 2-second budget.
"""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_session

router = APIRouter(tags=["health"])


class HealthResponse(BaseModel):
    """Liveness payload returned when the Database connection is reachable."""

    status: str


@router.get("/health")
async def health(
    session: Annotated[AsyncSession, Depends(get_session)],
) -> HealthResponse:
    """Return ``200`` when Postgres answers ``SELECT 1``, else ``503``.

    The :func:`app.db.get_session` dependency yields a plain SQLAlchemy
    :class:`~sqlalchemy.ext.asyncio.AsyncSession`, so the probe uses
    ``execute(text("SELECT 1"))``. Any error reaching the Database is surfaced
    as a ``503`` with a descriptive message rather than a bare ``500``.

    Raises:
        HTTPException: ``503`` when the Database connection is not reachable
            (Req 7.5).
    """
    try:
        await session.execute(text("SELECT 1"))
    except Exception as exc:  # noqa: BLE001 - any failure means the DB is unreachable
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database connection is not reachable",
        ) from exc
    return HealthResponse(status="ok")
