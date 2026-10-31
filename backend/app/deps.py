"""FastAPI dependencies: current-user resolution and team-scope guards.

Authentication is opaque for this project (Req 9.2): a :class:`~app.models.User`
carries an external ``auth_reference`` whose internal structure the backend does
not model, and no auth provider, token, or session is modeled. The
:func:`get_current_user` dependency is the demo stub that resolves the opaque
``X-Auth-Reference`` request header to the single seeded User whose
``auth_reference`` matches; real authentication is a future extension.

Team-scoped resources live under ``/api/teams/{team_id}/...`` and pass through
:func:`require_team_member` (any Membership in the team) or
:func:`require_team_leader` (a Membership with Role ``leader``). Each guard
resolves the acting User first, then loads the User's :class:`~app.models.Membership`
in the ``team_id`` from the path and raises ``HTTPException(403)`` when the
required Membership is absent (Req 10.4, 11.3, 11.5, 14.6). Public reads resolve
the User without requiring a Membership and therefore do not use these guards.
"""

from typing import Annotated
from uuid import UUID

from fastapi import Depends, Header, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.db import get_session
from app.models import Membership, User


async def get_current_user(
    auth_reference: Annotated[str, Header(alias="X-Auth-Reference")],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> User:
    """Resolve the opaque ``X-Auth-Reference`` header to the seeded User.

    This is the demo authentication stub (Req 9.2): the header value is treated
    as an opaque auth reference and matched against :attr:`User.auth_reference`,
    which is unique, so it resolves at most one User. FastAPI itself returns a
    ``422`` when the header is absent; a header that resolves to no User yields a
    ``401``. A present-but-blank header (empty or whitespace-only) passes
    FastAPI's required-header check, so it is rejected explicitly as a ``401``
    before any lookup runs, so a blank reference can never resolve a User.

    Raises:
        HTTPException: ``401`` when the ``auth_reference`` is blank or no User
            has the given ``auth_reference``.
    """
    if not auth_reference.strip():
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Unknown auth reference",
        )
    result = await session.execute(select(User).where(User.auth_reference == auth_reference))
    user = result.scalars().first()
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Unknown auth reference",
        )
    return user


async def _get_membership(session: AsyncSession, user_id: UUID, team_id: UUID) -> Membership | None:
    """Return the acting User's Membership in ``team_id``, or ``None``.

    A ``(user_id, team_id)`` pair is unique, so this resolves at most one
    Membership.
    """
    result = await session.execute(
        select(Membership).where(
            Membership.user_id == user_id,
            Membership.team_id == team_id,
        )
    )
    return result.scalars().first()


async def require_team_member(
    team_id: UUID,
    user: Annotated[User, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> Membership:
    """Allow the request only when the acting User belongs to ``team_id``.

    Returns the acting User's :class:`~app.models.Membership` in the team so
    callers can read its ``role`` without a second lookup.

    Raises:
        HTTPException: ``403`` when the User holds no Membership in ``team_id``
            (Req 11.3, 11.5, 14.6).
    """
    membership = await _get_membership(session, user.id, team_id)
    if membership is None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Not a member of this team",
        )
    return membership


async def require_team_leader(
    membership: Annotated[Membership, Depends(require_team_member)],
) -> Membership:
    """Allow the request only when the acting Membership has Role ``leader``.

    Builds on :func:`require_team_member`, so a non-member is already rejected
    with ``403`` before the role is checked.

    Raises:
        HTTPException: ``403`` when the acting Membership's role is not
            ``leader`` (Req 10.4).
    """
    if membership.role != "leader":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Team leader role required",
        )
    return membership
