"""Unit tests for ``app.models``: the shared column default helpers.

The ``Literal`` type aliases carry no runtime behavior (they are erased to
strings), so the tests exercise the default helpers that back the SQLModel
entities: :func:`app.models.uuid_pk` must generate distinct valid UUID4s and
:func:`app.models.utc_now` must return timezone-aware UTC datetimes at whole-
second precision. These run without a database connection.
"""

from datetime import UTC, datetime

from app import models


def test_uuid_pk_returns_version_4_uuid() -> None:
    value = models.uuid_pk()
    assert value.version == 4


def test_uuid_pk_returns_distinct_values() -> None:
    values = {models.uuid_pk() for _ in range(1000)}
    # A fresh random UUID4 each call, so all 1000 are distinct.
    assert len(values) == 1000


def test_utc_now_is_timezone_aware_utc() -> None:
    now = models.utc_now()
    assert now.tzinfo is not None
    # Normalized to UTC regardless of how the offset is spelled.
    assert now.utcoffset() == UTC.utcoffset(None)


def test_utc_now_has_second_precision() -> None:
    now = models.utc_now()
    # Truncated to whole seconds: at least one-second precision.
    assert now.microsecond == 0


def test_utc_now_tracks_the_clock() -> None:
    before = datetime.now(UTC).replace(microsecond=0)
    now = models.utc_now()
    after = datetime.now(UTC).replace(microsecond=0)
    # The timestamp reflects the current clock, bounded by calls around it.
    assert before <= now <= after
