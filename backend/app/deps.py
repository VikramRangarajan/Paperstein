"""FastAPI dependencies: current-user resolution and team-scope guards.

Authentication is a bearer JWT: a client logs in (``POST /api/sessions``) to get
an access token and sends it as ``Authorization: Bearer <token>`` on every
authenticated request. :func:`get_current_user` decodes and verifies the token
(:mod:`app.security`), loads the :class:`~app.models.User` it identifies, and
rejects anything invalid with a uniform ``401``.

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

from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.db import get_session
from app.models import Membership, User
from app.security import decode_token

# auto_error=False so a missing/blank Authorization header reaches our code and
# is rejected as a uniform 401, rather than FastAPI's default 403.
_bearer = HTTPBearer(auto_error=False)

_UNAUTHORIZED = HTTPException(
    status_code=status.HTTP_401_UNAUTHORIZED,
    detail="Not authenticated",
    headers={"WWW-Authenticate": "Bearer"},
)


async def get_current_user(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> User:
    """Resolve the ``Authorization: Bearer <token>`` JWT to its User.

    Rejects a missing/blank header, a token that fails signature/expiry
    verification, or a token whose user no longer exists — all with the same
    ``401`` so nothing is leaked about which check failed.

    Raises:
        HTTPException: ``401`` when the token is absent, invalid/expired, or
            identifies no User.
    """
    if credentials is None or not credentials.credentials.strip():
        raise _UNAUTHORIZED
    user_id = decode_token(credentials.credentials)
    if user_id is None:
        raise _UNAUTHORIZED
    result = await session.execute(select(User).where(User.id == user_id))
    user = result.scalars().first()
    if user is None:
        raise _UNAUTHORIZED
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
