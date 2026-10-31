"""Unit tests for ``app.models``: shared column defaults and identity entities.

The ``Literal`` type aliases carry no runtime behavior (they are erased to
strings), so the tests exercise the default helpers that back the SQLModel
entities: :func:`app.models.uuid_pk` must generate distinct valid UUID4s and
:func:`app.models.utc_now` must return timezone-aware UTC datetimes at whole-
second precision.

The identity/ownership entities (:class:`~app.models.User`,
:class:`~app.models.Team`, :class:`~app.models.Membership`) are verified at the
object and table-metadata level: constructing a SQLModel instance fires the
``default_factory`` defaults without a database, and SQLAlchemy's ``__table__``
introspection exposes the columns, foreign keys, and the unique constraint.
None of these tests open a live Postgres connection; the real persist-and-
retrieve round trip runs in CI against Postgres.
"""

from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import String, Table, UniqueConstraint
from sqlmodel import SQLModel

from app import models


def _table(name: str) -> Table:
    """Return the mapped SQLAlchemy ``Table`` for ``name`` from the metadata.

    Reading from ``SQLModel.metadata`` keeps the introspection statically typed
    (the model classes do not expose ``__table__`` to the type checker).
    """
    return SQLModel.metadata.tables[name]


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


def test_user_defaults_fire_on_construction() -> None:
    user = models.User(name="Ada", auth_reference="auth-ref-123")
    # The id/created_at defaults fire via default_factory, no database needed.
    assert user.id.version == 4
    assert user.created_at.tzinfo is not None
    assert user.created_at.microsecond == 0
    assert user.name == "Ada"
    assert user.auth_reference == "auth-ref-123"


def test_user_table_columns_and_constraints() -> None:
    table = _table("user")
    assert table.name == "user"
    assert set(table.c.keys()) == {"id", "name", "auth_reference", "created_at"}
    assert table.c.id.primary_key
    # auth_reference is unique and indexed so the opaque reference resolves one User.
    assert table.c.auth_reference.unique
    assert table.c.auth_reference.index


def test_team_defaults_fire_on_construction() -> None:
    team = models.Team(name="Reproducers")
    assert team.id.version == 4
    assert team.created_at.tzinfo is not None
    assert team.created_at.microsecond == 0
    assert team.name == "Reproducers"


def test_team_table_columns() -> None:
    table = _table("team")
    assert table.name == "team"
    assert set(table.c.keys()) == {"id", "name", "created_at"}
    assert table.c.id.primary_key


def test_membership_defaults_and_role() -> None:
    user_id = models.uuid_pk()
    team_id = models.uuid_pk()
    membership = models.Membership(user_id=user_id, team_id=team_id)
    assert membership.id.version == 4
    assert membership.user_id == user_id
    assert membership.team_id == team_id
    # Role defaults to "member" and is stored/typed as the Role Literal alias.
    assert membership.role == "member"


def test_membership_accepts_leader_role() -> None:
    membership = models.Membership(
        user_id=models.uuid_pk(), team_id=models.uuid_pk(), role="leader"
    )
    assert membership.role == "leader"


def test_membership_table_columns_and_foreign_keys() -> None:
    table = _table("membership")
    assert table.name == "membership"
    assert set(table.c.keys()) == {"id", "user_id", "team_id", "role"}
    assert table.c.id.primary_key
    # role persists as a plain string column, not an enum type.
    assert isinstance(table.c.role.type, String)
    user_fks = {fk.target_fullname for fk in table.c.user_id.foreign_keys}
    team_fks = {fk.target_fullname for fk in table.c.team_id.foreign_keys}
    assert user_fks == {"user.id"}
    assert team_fks == {"team.id"}


def test_membership_unique_user_team_constraint() -> None:
    table = _table("membership")
    unique_constraints = [
        constraint for constraint in table.constraints if isinstance(constraint, UniqueConstraint)
    ]
    # Exactly one unique constraint, over (user_id, team_id): a User joins a
    # given Team at most once.
    assert len(unique_constraints) == 1
    assert [column.name for column in unique_constraints[0].columns] == ["user_id", "team_id"]


def test_entities_use_uuid_primary_keys() -> None:
    # Every identity entity keys on a freshly generated UUID4 primary key.
    user = models.User(name="n", auth_reference="r")
    team = models.Team(name="t")
    membership = models.Membership(user_id=user.id, team_id=team.id)
    for identifier in (user.id, team.id, membership.id):
        assert isinstance(identifier, UUID)
        assert identifier.version == 4
    for name in ("user", "team", "membership"):
        assert _table(name).c.id.primary_key
