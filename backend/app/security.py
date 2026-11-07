"""Password hashing and JWT access-token helpers.

Passwords are hashed with bcrypt — the plaintext is never stored, logged, or
returned. Access tokens are JWTs signed with a secret read from the environment
(``JWT_SECRET``); the app refuses to start without it (see :mod:`app.main`). A
token carries the user id as its ``sub`` claim and an expiry, and
:func:`decode_token` returns that id only for a valid, unexpired signature.

Keeping all of this behind a few small pure-ish functions means routes and
dependencies never touch bcrypt or PyJWT directly, and the whole auth primitive
set is tested in one place.
"""

import os
from datetime import UTC, datetime, timedelta
from uuid import UUID

import bcrypt
import jwt

_ALGORITHM = "HS256"
# Access tokens live for this long; the frontend simply re-logs in after expiry.
ACCESS_TOKEN_TTL = timedelta(hours=12)


def get_jwt_secret() -> str:
    """Return the JWT signing secret from ``JWT_SECRET``.

    Raises:
        RuntimeError: when ``JWT_SECRET`` is unset or empty, so the app fails
            fast at startup rather than signing tokens with a blank key.
    """
    secret = os.environ.get("JWT_SECRET", "")
    if not secret:
        raise RuntimeError("JWT_SECRET required")
    return secret


def hash_password(password: str) -> str:
    """Return a bcrypt hash of ``password`` as a UTF-8 string for storage.

    The returned value embeds the salt and cost, so it is the only thing stored;
    the plaintext is discarded.
    """
    digest = bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt())
    return digest.decode("utf-8")


def verify_password(password: str, password_hash: str) -> bool:
    """Return whether ``password`` matches the stored bcrypt ``password_hash``.

    A malformed stored hash (e.g. an empty string) returns ``False`` rather than
    raising, so a corrupt row can never authenticate and never crashes login.
    """
    try:
        return bcrypt.checkpw(password.encode("utf-8"), password_hash.encode("utf-8"))
    except ValueError:
        return False


def create_access_token(user_id: UUID, *, now: datetime | None = None) -> str:
    """Return a signed JWT whose ``sub`` is ``user_id`` and that expires in TTL.

    ``now`` is injectable so tests can produce an already-expired token without
    sleeping; it defaults to the current UTC time.
    """
    issued_at = now if now is not None else datetime.now(UTC)
    payload = {
        "sub": str(user_id),
        "iat": issued_at,
        "exp": issued_at + ACCESS_TOKEN_TTL,
    }
    return jwt.encode(payload, get_jwt_secret(), algorithm=_ALGORITHM)


def decode_token(token: str) -> UUID | None:
    """Return the user id from a valid, unexpired ``token``, else ``None``.

    Verifies the signature and expiry with the configured secret. Any failure —
    bad signature, expired token, missing/invalid ``sub`` — yields ``None`` so
    the caller can reject with a uniform ``401`` without leaking which check
    failed.
    """
    try:
        payload = jwt.decode(token, get_jwt_secret(), algorithms=[_ALGORITHM])
    except jwt.InvalidTokenError:
        return None
    subject = payload.get("sub")
    if not isinstance(subject, str):
        return None
    try:
        return UUID(subject)
    except ValueError:
        return None
