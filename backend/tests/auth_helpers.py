"""Shared helpers for building authenticated test users and request headers.

The real auth is a bearer JWT (:mod:`app.security`), so tests build a
:class:`~app.models.User` with a hashed password and mint a token for it. These
helpers keep that one-liner out of every test module and ensure a ``JWT_SECRET``
is set for token signing/verification during the test run.
"""

from __future__ import annotations

import os
from uuid import UUID

from app.models import User
from app.security import create_access_token, hash_password

# Tests sign and verify tokens with this secret; set once at import so any test
# that mints or decodes a token has a stable key regardless of the environment.
TEST_JWT_SECRET = "test-jwt-secret-at-least-32-bytes-long!!"
os.environ.setdefault("JWT_SECRET", TEST_JWT_SECRET)

# A cheap fixed hash reused by users whose password is never checked, so tests
# do not pay bcrypt's cost per user unless they exercise login specifically.
_FIXED_HASH = hash_password("test-password")


def make_user(name: str = "Ada", username: str = "ada", user_id: UUID | None = None) -> User:
    """Build a persistable :class:`~app.models.User` with a valid password hash."""
    if user_id is None:
        return User(name=name, username=username, password_hash=_FIXED_HASH)
    return User(id=user_id, name=name, username=username, password_hash=_FIXED_HASH)


def auth_header(user: User) -> dict[str, str]:
    """Return an ``Authorization: Bearer`` header carrying ``user``'s access token."""
    return {"Authorization": f"Bearer {create_access_token(user.id)}"}


def bearer(token: str) -> dict[str, str]:
    """Return an ``Authorization: Bearer`` header for a raw ``token`` string."""
    return {"Authorization": f"Bearer {token}"}
