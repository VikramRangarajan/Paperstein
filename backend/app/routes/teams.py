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
from sqlmodel import col, select

from app.db import get_session
from app.deps import get_current_user, require_team_leader, require_team_member
from app.models import (
    AgentSession,
    Analysis_Result,
    Experiment,
    ExperimentRun,
    Fix_Record,
    KB_Edge,
    KB_Node,
    Knowledge_Base,
    Membership,
    Project,
    Project_Transcript,
    Report,
    Role,
    Team,
    User,
)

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


class TeamDetailResponse(BaseModel):
    """A single Team with the acting User's role in it."""

    id: UUID
    name: str
    role: Role


@router.get("/teams/{team_id}")
async def get_team(
    team_id: UUID,
    membership: Annotated[Membership, Depends(require_team_member)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> TeamDetailResponse:
    """Return a Team's detail, for any member (``403`` otherwise)."""
    result = await session.execute(select(Team).where(Team.id == team_id))
    team = result.scalars().first()
    if team is None:  # pragma: no cover - a membership implies the team exists
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Team not found")
    return TeamDetailResponse(id=team.id, name=team.name, role=membership.role)


class TeamUpdateRequest(BaseModel):
    """Body of a team rename: a new non-empty ``name``."""

    name: Annotated[str, Field(min_length=1, max_length=200)]


@router.patch("/teams/{team_id}")
async def update_team(
    team_id: UUID,
    payload: TeamUpdateRequest,
    _leader: Annotated[Membership, Depends(require_team_leader)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> TeamDetailResponse:
    """Rename a Team (leader only).

    Raises:
        HTTPException: ``403`` when the acting User is not the Team's leader;
            ``500`` on a persistence failure (rolled back).
    """
    result = await session.execute(select(Team).where(Team.id == team_id))
    team = result.scalars().first()
    if team is None:  # pragma: no cover - leadership implies the team exists
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Team not found")
    team.name = payload.name
    try:
        session.add(team)
        await session.commit()
    except Exception as exc:
        await session.rollback()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to rename the team",
        ) from exc
    return TeamDetailResponse(id=team.id, name=team.name, role=_leader.role)


async def _delete_rows(session: AsyncSession, model: type, column: object, value: UUID) -> None:
    """Delete every ``model`` row whose ``column`` equals ``value``.

    Rows are loaded with a single-equality ``select`` and deleted one by one, so
    the delete works against both Postgres and the in-memory test fake (neither a
    bulk ``DELETE`` nor an SQL cascade is used).
    """
    result = await session.execute(select(model).where(column == value))
    for row in result.scalars().all():
        await session.delete(row)


async def delete_team_cascade(session: AsyncSession, team_id: UUID) -> None:
    """Delete a Team and everything it owns, leaf-first (no SQL cascade exists).

    The order respects the foreign-key graph: experiment runs before experiments,
    per-project children before projects, KB edges before nodes before the KB,
    then memberships, then the Team. Papers and Repository_References are team
    agnostic and deliberately left in place. The caller owns the ``commit``.
    """
    project_result = await session.execute(select(Project.id).where(Project.team_id == team_id))
    project_ids = list(project_result.scalars().all())
    for project_id in project_ids:
        experiment_result = await session.execute(
            select(Experiment.id).where(Experiment.project_id == project_id)
        )
        for experiment_id in list(experiment_result.scalars().all()):
            await _delete_rows(session, ExperimentRun, ExperimentRun.experiment_id, experiment_id)
            await _delete_rows(session, Experiment, Experiment.id, experiment_id)
        await _delete_rows(session, Analysis_Result, Analysis_Result.project_id, project_id)
        await _delete_rows(session, Fix_Record, Fix_Record.project_id, project_id)
        await _delete_rows(session, Report, Report.project_id, project_id)
        await _delete_rows(session, AgentSession, AgentSession.project_id, project_id)
        await _delete_rows(session, Project_Transcript, Project_Transcript.project_id, project_id)
        await _delete_rows(session, Project, Project.id, project_id)

    kb_result = await session.execute(
        select(Knowledge_Base.id).where(Knowledge_Base.team_id == team_id)
    )
    for kb_id in list(kb_result.scalars().all()):
        await _delete_rows(session, KB_Edge, KB_Edge.knowledge_base_id, kb_id)
        await _delete_rows(session, KB_Node, KB_Node.knowledge_base_id, kb_id)
        await _delete_rows(session, Knowledge_Base, Knowledge_Base.id, kb_id)

    await _delete_rows(session, Membership, Membership.team_id, team_id)
    await _delete_rows(session, Team, Team.id, team_id)


@router.delete("/teams/{team_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_team(
    team_id: UUID,
    _leader: Annotated[Membership, Depends(require_team_leader)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> None:
    """Delete a Team and everything it owns (leader only).

    Cascades to the Team's memberships, knowledge base (nodes/edges), and
    projects (with their analyses, fixes, reports, agent sessions, experiments,
    and runs). This is destructive and irreversible.

    Raises:
        HTTPException: ``403`` when the acting User is not the leader; ``500`` on
            a persistence failure (rolled back).
    """
    try:
        await delete_team_cascade(session, team_id)
        await session.commit()
    except Exception as exc:
        await session.rollback()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to delete the team",
        ) from exc


class MemberResponse(BaseModel):
    """One member of a Team: the user, their display name, and their role."""

    user_id: UUID
    name: str
    username: str
    role: Role


@router.get("/teams/{team_id}/members")
async def list_members(
    team_id: UUID,
    _membership: Annotated[Membership, Depends(require_team_member)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> list[MemberResponse]:
    """List a Team's members with their roles (any member; ``403`` otherwise)."""
    statement = (
        select(Membership.user_id, User.name, User.username, Membership.role)
        .join(User, col(User.id) == Membership.user_id)
        .where(Membership.team_id == team_id)
        .order_by(col(User.username))
    )
    result = await session.execute(statement)
    return [
        MemberResponse(user_id=row.user_id, name=row.name, username=row.username, role=row.role)
        for row in result.all()
    ]


class AddMemberRequest(BaseModel):
    """Body of an add-member request: the ``username`` to add as a member."""

    username: Annotated[str, Field(min_length=1)]


@router.post("/teams/{team_id}/members", status_code=status.HTTP_201_CREATED)
async def add_member(
    team_id: UUID,
    payload: AddMemberRequest,
    _leader: Annotated[Membership, Depends(require_team_leader)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> MemberResponse:
    """Add an existing User (by username) to the Team as a ``member`` (leader only).

    Raises:
        HTTPException: ``403`` when the acting User is not the leader; ``404``
            when no User has that username; ``409`` when they are already a
            member; ``500`` on a persistence failure (rolled back).
    """
    user_result = await session.execute(select(User).where(User.username == payload.username))
    user = user_result.scalars().first()
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="No user with that username"
        )

    existing = await session.execute(
        select(Membership).where(Membership.user_id == user.id, Membership.team_id == team_id)
    )
    if existing.scalars().first() is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="User is already a member of this team",
        )

    membership = Membership(user_id=user.id, team_id=team_id, role="member")
    try:
        session.add(membership)
        await session.commit()
    except Exception as exc:
        await session.rollback()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to add the member",
        ) from exc
    return MemberResponse(user_id=user.id, name=user.name, username=user.username, role="member")


@router.delete("/teams/{team_id}/members/{user_id}", status_code=status.HTTP_204_NO_CONTENT)
async def remove_member(
    team_id: UUID,
    user_id: UUID,
    membership: Annotated[Membership, Depends(require_team_member)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> None:
    """Remove a member from a Team.

    A leader may remove any non-leader member. A non-leader may remove only
    themselves (leave the team). The sole leader can never be removed — they
    must delete the team instead. ``membership`` is the acting User's own
    membership, from the member guard.

    Raises:
        HTTPException: ``403`` when a non-leader targets someone else; ``404``
            when the target is not a member; ``409`` when removing the leader;
            ``500`` on a persistence failure (rolled back).
    """
    acting_is_leader = membership.role == "leader"
    removing_self = user_id == membership.user_id
    if not acting_is_leader and not removing_self:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only a leader can remove another member",
        )

    target_result = await session.execute(
        select(Membership).where(Membership.user_id == user_id, Membership.team_id == team_id)
    )
    target = target_result.scalars().first()
    if target is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="User is not a member of this team",
        )
    if target.role == "leader":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="The team leader cannot be removed; delete the team instead",
        )

    try:
        await session.delete(target)
        await session.commit()
    except Exception as exc:
        await session.rollback()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to remove the member",
        ) from exc
