"""Unit tests for :mod:`app.security`: password hashing and JWT helpers.

These exercise the auth primitives in isolation — hashing/verification, token
round-trips, expiry, tampering, and the ``JWT_SECRET`` guard — so the dependency
and route tests can trust them.
"""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import jwt
import pytest

from app import security


@pytest.fixture(autouse=True)
def _jwt_secret(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("JWT_SECRET", "unit-test-secret-at-least-32-bytes-long!")


def test_get_jwt_secret_returns_env_value(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("JWT_SECRET", "abc123")
    assert security.get_jwt_secret() == "abc123"


@pytest.mark.parametrize("value", ["", None])
def test_get_jwt_secret_requires_a_value(
    monkeypatch: pytest.MonkeyPatch, value: str | None
) -> None:
    if value is None:
        monkeypatch.delenv("JWT_SECRET", raising=False)
    else:
        monkeypatch.setenv("JWT_SECRET", value)
    with pytest.raises(RuntimeError, match="JWT_SECRET required"):
        security.get_jwt_secret()


def test_hash_password_is_salted_and_verifiable() -> None:
    first = security.hash_password("hunter2")
    second = security.hash_password("hunter2")
    # Different salts → different hashes, neither equal to the plaintext.
    assert first != second
    assert "hunter2" not in first
    assert security.verify_password("hunter2", first)
    assert security.verify_password("hunter2", second)


def test_verify_password_rejects_a_wrong_password() -> None:
    digest = security.hash_password("correct")
    assert security.verify_password("wrong", digest) is False


def test_verify_password_returns_false_for_a_malformed_hash() -> None:
    # A corrupt/empty stored hash must never authenticate and must not raise.
    assert security.verify_password("anything", "") is False


def test_access_token_round_trips_to_the_user_id() -> None:
    user_id = uuid4()
    token = security.create_access_token(user_id)
    assert security.decode_token(token) == user_id


def test_decode_token_rejects_an_expired_token() -> None:
    user_id = uuid4()
    long_ago = datetime.now(UTC) - security.ACCESS_TOKEN_TTL - timedelta(minutes=1)
    token = security.create_access_token(user_id, now=long_ago)
    assert security.decode_token(token) is None


def test_decode_token_rejects_a_token_signed_with_another_secret(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    forged = jwt.encode(
        {"sub": str(uuid4())}, "some-other-secret-at-least-32-bytes-long", algorithm="HS256"
    )
    assert security.decode_token(forged) is None


def test_decode_token_rejects_garbage() -> None:
    assert security.decode_token("not.a.jwt") is None


def test_decode_token_rejects_a_non_uuid_subject() -> None:
    token = jwt.encode({"sub": "not-a-uuid"}, security.get_jwt_secret(), algorithm="HS256")
    assert security.decode_token(token) is None


def test_decode_token_rejects_a_missing_subject() -> None:
    token = jwt.encode({"foo": "bar"}, security.get_jwt_secret(), algorithm="HS256")
    assert security.decode_token(token) is None


def test_decode_token_rejects_a_non_string_subject() -> None:
    token = jwt.encode({"sub": 123}, security.get_jwt_secret(), algorithm="HS256")
    assert security.decode_token(token) is None
