"""Team creation route.

``POST /api/teams`` lets any authenticated User create a new Team and bootstrap
the ownership model the rest of the backend relies on. The acting User is
resolved from the opaque ``X-Auth-Reference`` header through the
:func:`~app.deps.get_current_user` dependency (not a team guard: there is no
Team yet, and any authenticated user may create one, Req 10.1).

In a single transaction the handler persists three rows (Req 10.1, 10.3, 10.6,
14.1):

- a new :class:`~app.models.Team` named by the request (Req 10.1);
- exactly one :class:`~app.models.Membership` joining the acting User to that
  Team with Role ``leader`` — so the creator leads the Team and a solo User is a
  Team of one with that user as its leader (Req 10.1, 10.3, 10.6);
- exactly one :class:`~app.models.Knowledge_Base` owned by the new Team, as the
  Backend must create one Knowledge Base whenever it creates a Team (Req 14.1).

The request model validates the team ``name`` as a non-empty string at the edge,
so FastAPI returns a clean ``422`` before the handler runs and no Team is created
on blank input. All three inserts share one transaction; a persistence failure
rolls it back so no partial Team, Membership, or Knowledge_Base is left behind,
surfaced as ``500`` exactly as :func:`~app.routes.projects.submit_project` does.
On success the handler returns ``201`` with the created Team's id and name and
the leader Membership's id.
"""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_session
from app.deps import get_current_user
from app.models import Knowledge_Base, Membership, Team, User

router = APIRouter(tags=["teams"])


class TeamCreationRequest(BaseModel):
    """Body of a team-creation request.

    ``name`` is the Team's display name, constrained to a non-empty string so a
    blank name is rejected with ``422`` before the handler runs and no Team is
    created on bad input (Req 10.1).
    """

    name: Annotated[str, Field(min_length=1)]


class TeamCreationResponse(BaseModel):
    """Payload returned when a Team is created (Req 10.1, 10.3).

    Carries the new Team's ``id`` and ``name`` and the ``membership_id`` of the
    leader Membership created for the acting User, so the caller can reference
    both the Team and its bootstrap leadership.
    """

    id: UUID
    name: str
    membership_id: UUID


@router.post("/teams", status_code=status.HTTP_201_CREATED)
async def create_team(
    payload: TeamCreationRequest,
    user: Annotated[User, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> TeamCreationResponse:
    """Create a Team, its leader Membership, and its Knowledge Base.

    The acting User is resolved from the ``X-Auth-Reference`` header by
    :func:`~app.deps.get_current_user` (any authenticated user may create a Team;
    an absent header yields ``422`` and a blank/unknown reference ``401``). A
    :class:`~app.models.Team` is created from the request ``name``, a single
    :class:`~app.models.Membership` joins the acting User to it with Role
    ``leader`` (Req 10.1, 10.3, 10.6), and exactly one
    :class:`~app.models.Knowledge_Base` is created for the new Team (Req 14.1).
    All three inserts share one transaction; the ids come from the model
    default factories before commit, so the Membership and Knowledge_Base link
    to the Team without a round trip.

    Raises:
        HTTPException: ``500`` when persisting the Team fails; the transaction is
            rolled back first so no partial Team, Membership, or Knowledge_Base
            is left behind.
    """
    team = Team(name=payload.name)
    membership = Membership(user_id=user.id, team_id=team.id, role="leader")
    knowledge_base = Knowledge_Base(team_id=team.id)
    try:
        session.add(team)
        session.add(membership)
        session.add(knowledge_base)
        await session.commit()
    except Exception as exc:
        await session.rollback()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to persist the team",
        ) from exc

    return TeamCreationResponse(id=team.id, name=team.name, membership_id=membership.id)
