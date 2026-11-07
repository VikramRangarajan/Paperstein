"""Current-user routes: identity, team membership, projects, and self-service.

These endpoints all act on the acting User resolved from the
``Authorization: Bearer <token>`` JWT via :func:`~app.deps.get_current_user`
(an absent/blank token yields ``401``). ``GET /api/me`` echoes the user's
identity; ``GET /api/me/teams`` lists the Teams they belong to with their role;
``GET /api/me/projects`` lists every Project across those Teams. The mutation
routes let a user manage their own account: ``PATCH /api/me`` updates the
display name, ``PUT /api/me/password`` changes the password (verifying the
current one first), and ``DELETE /api/me`` deletes the account — refused with
``409`` while the user still leads any Team, since a Team must keep its single
leader.
"""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import col, select

from app.db import get_session
from app.deps import get_current_user
from app.models import Membership, Project, Role, Team, User
from app.security import hash_password, verify_password

router = APIRouter(tags=["me"])


class CurrentUserResponse(BaseModel):
    """The resolved acting User's identity (not ownership)."""

    id: UUID
    name: str
    username: str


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
        username=user.username,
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


class ProjectSummaryResponse(BaseModel):
    """One of the acting User's Projects: id, name, status, and owning team."""

    id: UUID
    name: str
    status: str
    team_id: UUID


@router.get("/me/projects")
async def list_my_projects(
    user: Annotated[User, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> list[ProjectSummaryResponse]:
    """Return every Project owned by a Team the acting User belongs to.

    Resolves the User's Team memberships, then returns the Projects of those
    Teams (not only the ones the User personally submitted), ordered by newest
    first. A User in no Team, or whose Teams own no Project, gets an empty list.
    """
    membership_result = await session.execute(
        select(Membership.team_id).where(Membership.user_id == user.id)
    )
    team_ids = [row for row in membership_result.scalars().all()]
    if not team_ids:
        return []
    statement = (
        select(Project)
        .where(col(Project.team_id).in_(team_ids))
        .order_by(col(Project.created_at).desc(), col(Project.id))
    )
    result = await session.execute(statement)
    return [
        ProjectSummaryResponse(
            id=project.id, name=project.name, status=project.status, team_id=project.team_id
        )
        for project in result.scalars().all()
    ]


class UpdateProfileRequest(BaseModel):
    """Body of a profile update: a new non-empty display ``name``."""

    name: Annotated[str, Field(min_length=1, max_length=200)]


@router.patch("/me")
async def update_profile(
    payload: UpdateProfileRequest,
    user: Annotated[User, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> CurrentUserResponse:
    """Update the acting User's display name (username is immutable).

    Raises:
        HTTPException: ``500`` when the update fails; the transaction is rolled
            back first so the stored name is unchanged.
    """
    user.name = payload.name
    try:
        session.add(user)
        await session.commit()
    except Exception as exc:
        await session.rollback()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to update the profile",
        ) from exc
    return CurrentUserResponse(id=user.id, name=user.name, username=user.username)


class ChangePasswordRequest(BaseModel):
    """Body of a password change: the current password and the new one."""

    current_password: Annotated[str, Field(min_length=1)]
    new_password: Annotated[str, Field(min_length=8, max_length=200)]


@router.put("/me/password", status_code=status.HTTP_204_NO_CONTENT)
async def change_password(
    payload: ChangePasswordRequest,
    user: Annotated[User, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> None:
    """Change the acting User's password after verifying the current one.

    A wrong ``current_password`` yields ``403`` so a stolen token alone cannot
    rotate the password. On success the new bcrypt hash is stored and ``204`` is
    returned. Existing tokens remain valid until they expire (there is no token
    revocation list in this demo).

    Raises:
        HTTPException: ``403`` when ``current_password`` does not match; ``500``
            when the update fails (rolled back, password unchanged).
    """
    if not verify_password(payload.current_password, user.password_hash):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Current password is incorrect",
        )
    user.password_hash = hash_password(payload.new_password)
    try:
        session.add(user)
        await session.commit()
    except Exception as exc:
        await session.rollback()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to change the password",
        ) from exc


@router.delete("/me", status_code=status.HTTP_204_NO_CONTENT)
async def delete_account(
    user: Annotated[User, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> None:
    """Delete the acting User's account, unless they lead any Team.

    A Team keeps exactly one leader and ownership is never transferred, so an
    account that leads a Team cannot be deleted — doing so would orphan the Team.
    Such a request is refused with ``409`` naming the blocker; the User must
    delete or hand off those Teams first (deleting a Team is a separate leader
    action). A User who leads nothing is removed along with their memberships.

    Raises:
        HTTPException: ``409`` when the User leads at least one Team; ``500`` on
            a persistence failure (rolled back).
    """
    leader_result = await session.execute(
        select(Membership).where(Membership.user_id == user.id, Membership.role == "leader")
    )
    if leader_result.scalars().first() is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Delete or hand off the teams you lead before deleting your account",
        )
    member_result = await session.execute(select(Membership).where(Membership.user_id == user.id))
    memberships = list(member_result.scalars().all())
    try:
        for membership in memberships:
            await session.delete(membership)
        await session.delete(user)
        await session.commit()
    except Exception as exc:
        await session.rollback()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to delete the account",
        ) from exc
