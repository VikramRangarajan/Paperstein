"""Agent session retrieval route.

``GET /api/sessions/{session_id}`` returns a single :class:`~app.models.AgentSession`
with an explicit typed response model (Req 18.1, 18.3). The id is parsed from the
path so a malformed id yields ``400`` and a well-formed but unknown id yields
``404`` — the same shape established by Task 8.2's ``GET /api/projects/{project_id}``.

Access is team-scoped (Req 18.3): the AgentSession is returned only when the
acting User is a member of the session's Owning_Team (``AgentSession.team_id``),
otherwise ``403``. Since the owning team is known only after the session row is
loaded, the acting User is resolved via :func:`~app.deps.get_current_user` and
the Membership is then looked up manually against the session's ``team_id``,
mirroring how the single-project route handles a private Project.
"""

from datetime import datetime
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.db import get_session
from app.deps import get_current_user
from app.models import AgentSession, Membership, User

router = APIRouter(tags=["sessions"])


class AgentSessionResponse(BaseModel):
    """Retrieval payload for a single AgentSession (Req 18.1, 18.3).

    ``session_id`` is the AgentSession's id, ``project_id`` and ``team_id`` scope
    it to its Project and Owning_Team, ``started_by_user_id`` is the attribution
    reference for the User who started it, ``started_at`` is the UTC start
    timestamp, and ``agent_metadata`` is the coding-agent run metadata.
    """

    session_id: UUID
    project_id: UUID
    team_id: UUID
    started_by_user_id: UUID
    started_at: datetime
    agent_metadata: dict[str, Any]


def _parse_session_id(session_id: str) -> UUID:
    """Parse ``session_id`` into a :class:`~uuid.UUID`, else raise ``400``.

    The route accepts the id as a plain ``str`` so a malformed identifier yields
    a ``400`` rather than FastAPI's default ``422`` for a non-UUID path param,
    matching the single-project route. An unknown-but-well-formed id is
    distinguished later as a ``404``.

    Raises:
        HTTPException: ``400`` when ``session_id`` is not a valid UUID.
    """
    try:
        return UUID(session_id)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Malformed session identifier",
        ) from exc


@router.get("/sessions/{session_id}")
async def get_session_record(
    session_id: str,
    user: Annotated[User, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> AgentSessionResponse:
    """Return a single AgentSession, enforcing team-scoped access.

    ``session_id`` is parsed from the path: a malformed id yields ``400`` and a
    well-formed but unknown id yields ``404``. The AgentSession is returned only
    when the acting User is a member of its Owning_Team (``team_id``); otherwise
    a ``403`` is raised (Req 18.3). The owning team is known only after the
    session row is loaded, so the Membership lookup runs against the loaded
    ``team_id``.

    Raises:
        HTTPException: ``400`` on a malformed id, ``404`` on an unknown id, or
            ``403`` when the acting User is not a member of the session's team.
    """
    parsed_id = _parse_session_id(session_id)
    result = await session.execute(select(AgentSession).where(AgentSession.id == parsed_id))
    agent_session = result.scalars().first()
    if agent_session is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Session not found",
        )
    membership_result = await session.execute(
        select(Membership).where(
            Membership.user_id == user.id,
            Membership.team_id == agent_session.team_id,
        )
    )
    if membership_result.scalars().first() is None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Not a member of this session's team",
        )

    return AgentSessionResponse(
        session_id=agent_session.id,
        project_id=agent_session.project_id,
        team_id=agent_session.team_id,
        started_by_user_id=agent_session.started_by_user_id,
        started_at=agent_session.started_at,
        agent_metadata=agent_session.agent_metadata,
    )
