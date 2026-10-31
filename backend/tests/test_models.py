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
from sqlalchemy.dialects.postgresql import JSONB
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


def test_repository_reference_defaults_and_fields() -> None:
    ref = models.Repository_Reference(
        host_url="https://github.com", owner="octocat", name="hello-world"
    )
    assert ref.id.version == 4
    assert ref.host_url == "https://github.com"
    assert ref.owner == "octocat"
    assert ref.name == "hello-world"


def test_repository_reference_table_columns() -> None:
    table = _table("repository_reference")
    assert table.name == "repository_reference"
    assert set(table.c.keys()) == {"id", "host_url", "owner", "name"}
    assert table.c.id.primary_key


def test_paper_defaults_fire_on_construction() -> None:
    paper = models.Paper(source_ref="arxiv:1234.5678")
    assert paper.id.version == 4
    assert paper.source_ref == "arxiv:1234.5678"
    # extracted_metadata defaults to an empty JSONB document, not None.
    assert paper.extracted_metadata == {}
    # The repository reference is optional: a paper may have no published code.
    assert paper.repository_reference_id is None


def test_paper_accepts_metadata_and_repository_reference() -> None:
    ref_id = models.uuid_pk()
    paper = models.Paper(
        source_ref="arxiv:1234.5678",
        extracted_metadata={"title": "A Paper", "authors": ["Ada"]},
        repository_reference_id=ref_id,
    )
    assert paper.extracted_metadata == {"title": "A Paper", "authors": ["Ada"]}
    assert paper.repository_reference_id == ref_id


def test_paper_table_columns_and_foreign_keys() -> None:
    table = _table("paper")
    assert table.name == "paper"
    assert set(table.c.keys()) == {
        "id",
        "source_ref",
        "extracted_metadata",
        "repository_reference_id",
    }
    assert table.c.id.primary_key
    # extracted_metadata is a non-null JSONB column.
    assert isinstance(table.c.extracted_metadata.type, JSONB)
    assert not table.c.extracted_metadata.nullable
    # repository_reference_id is a nullable FK to repository_reference.
    assert table.c.repository_reference_id.nullable
    ref_fks = {fk.target_fullname for fk in table.c.repository_reference_id.foreign_keys}
    assert ref_fks == {"repository_reference.id"}


def test_project_defaults_fire_on_construction() -> None:
    team_id = models.uuid_pk()
    paper_id = models.uuid_pk()
    user_id = models.uuid_pk()
    project = models.Project(
        name="Reproduce A Paper",
        team_id=team_id,
        paper_id=paper_id,
        created_by_user_id=user_id,
    )
    assert project.id.version == 4
    assert project.created_at.tzinfo is not None
    assert project.created_at.microsecond == 0
    assert project.name == "Reproduce A Paper"
    assert project.team_id == team_id
    assert project.paper_id == paper_id
    assert project.created_by_user_id == user_id
    # visibility defaults to private (Req 11.2) and status to submitted.
    assert project.visibility == "private"
    assert project.status == "submitted"
    # Optional reporting fields default to None.
    assert project.repo_url is None
    assert project.error_message is None
    assert project.rejection_reason is None
    # The metadata JSONB is exposed as project_metadata, defaulting to empty.
    assert project.project_metadata == {}


def test_project_accepts_overrides() -> None:
    project = models.Project(
        name="Reproduce A Paper",
        team_id=models.uuid_pk(),
        paper_id=models.uuid_pk(),
        created_by_user_id=models.uuid_pk(),
        visibility="public",
        status="completed",
        repo_url="https://github.com/octocat/hello-world",
        error_message="boom",
        rejection_reason="needs GPU",
        project_metadata={"notes": "n"},
    )
    assert project.visibility == "public"
    assert project.status == "completed"
    assert project.repo_url == "https://github.com/octocat/hello-world"
    assert project.error_message == "boom"
    assert project.rejection_reason == "needs GPU"
    assert project.project_metadata == {"notes": "n"}


def test_project_table_columns_and_foreign_keys() -> None:
    table = _table("project")
    assert table.name == "project"
    # The reserved metadata attribute is mapped to the metadata column.
    assert set(table.c.keys()) == {
        "id",
        "name",
        "team_id",
        "paper_id",
        "created_by_user_id",
        "visibility",
        "status",
        "repo_url",
        "error_message",
        "rejection_reason",
        "metadata",
        "created_at",
    }
    assert table.c.id.primary_key
    # visibility and status persist as plain string columns, not enum types.
    assert isinstance(table.c.visibility.type, String)
    assert isinstance(table.c.status.type, String)
    # metadata is a non-null JSONB column.
    assert isinstance(table.c.metadata.type, JSONB)
    assert not table.c.metadata.nullable
    # The owning/attribution foreign keys resolve to their target tables.
    team_fks = {fk.target_fullname for fk in table.c.team_id.foreign_keys}
    paper_fks = {fk.target_fullname for fk in table.c.paper_id.foreign_keys}
    user_fks = {fk.target_fullname for fk in table.c.created_by_user_id.foreign_keys}
    assert team_fks == {"team.id"}
    assert paper_fks == {"paper.id"}
    assert user_fks == {"user.id"}
    # The required FKs are non-null; optional reporting columns are nullable.
    assert not table.c.team_id.nullable
    assert not table.c.paper_id.nullable
    assert not table.c.created_by_user_id.nullable
    assert table.c.repo_url.nullable
    assert table.c.error_message.nullable
    assert table.c.rejection_reason.nullable
