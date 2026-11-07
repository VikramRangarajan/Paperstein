"""Current-user routes: identity and team membership for the signed-in User.

These are read-only convenience endpoints for a client that has resolved an
identity through the opaque ``X-Auth-Reference`` header. ``GET /api/me`` echoes
the resolved :class:`~app.models.User` so a client can validate a reference at
login and show who is signed in without a second lookup. ``GET /api/me/teams``
returns every Team the acting User belongs to, each with the User's Role in it,
so a client can offer a team picker without the User pasting a Team id — the
backend otherwise exposes no way to discover a User's Teams, since
:class:`~app.models.Membership` is used only as a server-side access guard.

Both routes resolve the acting User via :func:`~app.deps.get_current_user`: an
absent ``X-Auth-Reference`` yields ``422`` and a blank/unknown reference ``401``,
exactly as every other authenticated route.
"""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import col, select

from app.db import get_session
from app.deps import get_current_user
from app.models import Membership, Role, Team, User

router = APIRouter(tags=["me"])


class CurrentUserResponse(BaseModel):
    """The resolved acting User's identity (not ownership)."""

    id: UUID
    name: str
    auth_reference: str


class MembershipResponse(BaseModel):
    """One Team the acting User belongs to, with the User's Role in it."""

    team_id: UUID
    team_name: str
    role: Role


@router.get("/me")
async def get_me(
    user: Annotated[User, Depends(get_current_user)],
) -> CurrentUserResponse:
    """Return the acting User resolved from ``X-Auth-Reference``.

    Lets a client confirm a reference is valid (a bad one is already rejected by
    :func:`~app.deps.get_current_user` with ``401``) and show the signed-in
    User's display name without a second request.
    """
    return CurrentUserResponse(
        id=user.id,
        name=user.name,
        auth_reference=user.auth_reference,
    )


@router.get("/me/teams")
async def list_my_teams(
    user: Annotated[User, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> list[MembershipResponse]:
    """Return every Team the acting User belongs to, with their Role in each.

    Joins the acting User's :class:`~app.models.Membership` rows to their Teams
    and returns one entry per membership, ordered by Team name for a stable
    picker. A User in no Team gets an empty list.
    """
    statement = (
        select(Membership.team_id, Team.name, Membership.role)
        .join(Team, col(Team.id) == Membership.team_id)
        .where(Membership.user_id == user.id)
        .order_by(col(Team.name), col(Membership.team_id))
    )
    result = await session.execute(statement)
    return [
        MembershipResponse(team_id=row.team_id, team_name=row.name, role=row.role)
        for row in result.all()
    ]
