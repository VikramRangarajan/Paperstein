"""Sign-up and login routes.

``POST /api/users`` registers a new User: it hashes the chosen password with
bcrypt (:mod:`app.security`) and stores it, rejecting a username that is already
taken with ``409``. ``POST /api/sessions`` logs in: it verifies the password
against the stored hash and returns a signed JWT access token the client sends
as ``Authorization: Bearer <token>`` on every authenticated request.

Neither route requires authentication (they are how a client *gets*
authenticated). No endpoint lists Users, and the password hash is never
returned — the only user-shaped payload a client receives is its own identity
via :class:`~app.routes.me.CurrentUserResponse`.
"""

import os
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.db import get_session
from app.models import User
from app.routes.me import CurrentUserResponse
from app.security import create_access_token, hash_password, verify_password

router = APIRouter(tags=["auth"])

SIGNUP_DISABLED_DETAIL = "Account creation is disabled during the Kiroween judging period."
_TRUTHY = frozenset({"1", "true", "yes"})


def signup_enabled() -> bool:
    """Return whether self-service sign-up is on.

    Controlled by ``PAPERSTEIN_SIGNUP_ENABLED``: only ``1``/``true``/``yes``
    (case-insensitive, surrounding whitespace ignored) enable it. Unset or any
    other value leaves it disabled, so a public deployment is closed by default.
    """
    return os.environ.get("PAPERSTEIN_SIGNUP_ENABLED", "").strip().lower() in _TRUTHY


class SignUpRequest(BaseModel):
    """Body of a sign-up request.

    ``name`` is the display name, ``username`` the unique login handle, and
    ``password`` the plaintext (hashed server-side, never stored). All three are
    constrained at the edge so a blank value is a clean ``422``; the password
    has a minimum length as a floor against trivially weak credentials.
    """

    name: Annotated[str, Field(min_length=1, max_length=200)]
    username: Annotated[str, Field(min_length=1, max_length=100)]
    password: Annotated[str, Field(min_length=8, max_length=200)]


class LoginRequest(BaseModel):
    """Body of a login request: the username and password to verify."""

    username: Annotated[str, Field(min_length=1)]
    password: Annotated[str, Field(min_length=1)]


class TokenResponse(BaseModel):
    """A successful login: the bearer token and the signed-in user's identity."""

    access_token: str
    token_type: str = "bearer"
    user: CurrentUserResponse


@router.post("/users", status_code=status.HTTP_201_CREATED)
async def sign_up(
    payload: SignUpRequest,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> CurrentUserResponse:
    """Register a new User and return its (non-secret) identity.

    The password is bcrypt-hashed before persistence; the plaintext is never
    stored. A username that is already taken yields ``409`` — enforced both by a
    pre-check and by the unique constraint (so a race still fails cleanly rather
    than creating a duplicate).

    Raises:
        HTTPException: ``403`` when sign-up is disabled (the default); ``409``
            when the username already exists; ``422`` (from the request model)
            on a blank/short field.
    """
    if not signup_enabled():
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail=SIGNUP_DISABLED_DETAIL)
    existing = await session.execute(select(User).where(User.username == payload.username))
    if existing.scalars().first() is not None:
        raise HTTPException(status.HTTP_409_CONFLICT, detail="Username already taken")

    user = User(
        name=payload.name,
        username=payload.username,
        password_hash=hash_password(payload.password),
    )
    session.add(user)
    try:
        await session.commit()
    except IntegrityError as exc:
        # Lost the race on the unique username between the pre-check and commit.
        await session.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, detail="Username already taken") from exc

    return CurrentUserResponse(id=user.id, name=user.name, username=user.username)


@router.post("/sessions")
async def login(
    payload: LoginRequest,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> TokenResponse:
    """Verify credentials and return a bearer access token.

    A wrong username or a wrong password both yield the same ``401`` with a
    generic message, so the response never reveals whether the username exists.

    Raises:
        HTTPException: ``401`` when the username is unknown or the password does
            not match.
    """
    result = await session.execute(select(User).where(User.username == payload.username))
    user = result.scalars().first()
    if user is None or not verify_password(payload.password, user.password_hash):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Incorrect username or password",
        )
    token = create_access_token(user.id)
    return TokenResponse(
        access_token=token,
        user=CurrentUserResponse(id=user.id, name=user.name, username=user.username),
    )
