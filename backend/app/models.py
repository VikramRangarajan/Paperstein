"""Domain value sets and shared column defaults for the data model.

Fixed value sets are expressed as ``Literal`` type aliases rather than enums
(per the project's Python standards): they need no imports at the use site,
persist as plain strings, and let the type checker narrow the unions precisely
with exhaustiveness checking. SQLModel table columns store them as ``str`` and
validate the allowed values at the Pydantic/request layer.

The default helpers here (:func:`uuid_pk` for primary keys and
:func:`utc_now` for ``created_at``-style timestamps) are the single source of
truth reused by the SQLModel entities defined in later tasks, so every table
generates identifiers and timestamps the same way.
"""

from datetime import UTC, datetime
from typing import Any, Literal
from uuid import UUID, uuid4

from sqlalchemy import Column, String
from sqlalchemy.dialects.postgresql import JSONB
from sqlmodel import Field, SQLModel, UniqueConstraint

type Role = Literal["leader", "member"]
type Visibility = Literal["public", "private"]
type ProjectStatus = Literal[
    "submitted",
    "analyzing",
    "forking",
    "fixing",
    "verifying",
    "completed",
    "failed",
    "rejected",
]
type FixCategory = Literal[
    "dependencies",
    "structure",
    "documentation",
    "entry_point",
    "reproducibility",
]
type RunVariant = Literal["baseline", "fixed"]
type RunStatus = Literal["queued", "running", "succeeded", "failed"]


def uuid_pk() -> UUID:
    """Return a fresh random UUID4 for use as a primary-key default.

    Each call yields a distinct version-4 UUID, so SQLModel entities can use it
    as a ``default_factory`` to generate identifiers without a database round
    trip.
    """
    return uuid4()


def utc_now() -> datetime:
    """Return the current timezone-aware UTC time at ≥1s precision.

    The result is always timezone-aware (``tzinfo`` is :data:`~datetime.UTC`)
    and truncated to whole seconds, so ``created_at``-style columns store a
    consistent, second-precision UTC timestamp regardless of the host clock's
    sub-second resolution.
    """
    return datetime.now(UTC).replace(microsecond=0)


class User(SQLModel, table=True):
    """A persisted actor: the unit of attribution, never of ownership.

    A User carries a UUID4 primary key (its ``uid``), a display ``name``, and an
    opaque external ``auth_reference`` whose internal structure the backend does
    not model. A single User may hold :class:`Membership` in many Teams, so the
    identity lives here while access is decided per Team on the Membership.

    SQLModel derives the ``user`` table name from the class name.
    """

    id: UUID = Field(default_factory=uuid_pk, primary_key=True)
    name: str
    auth_reference: str = Field(index=True, unique=True)
    created_at: datetime = Field(default_factory=utc_now)


class Team(SQLModel, table=True):
    """The ownership and access boundary.

    A Team owns Projects and exactly one Knowledge Base and has one or more
    members (a solo User is a Team of one). Ownership of every valuable artifact
    resolves to a Team; the acting User reaches it through a :class:`Membership`.

    SQLModel derives the ``team`` table name from the class name.
    """

    id: UUID = Field(default_factory=uuid_pk, primary_key=True)
    name: str
    created_at: datetime = Field(default_factory=utc_now)


class Membership(SQLModel, table=True):
    """A persisted association between a :class:`User` and a :class:`Team`.

    The ``role`` lives on the Membership (not the User), so the same User may be
    a ``leader`` in one Team and a ``member`` in another. It is typed as
    :data:`Role` for precise narrowing but persisted as a plain ``str`` column.
    The ``(user_id, team_id)`` pair is unique: a User joins a given Team at most
    once. SQLModel derives the ``membership`` table name from the class name.
    """

    __table_args__ = (UniqueConstraint("user_id", "team_id", name="uq_membership_user_team"),)

    id: UUID = Field(default_factory=uuid_pk, primary_key=True)
    user_id: UUID = Field(foreign_key="user.id", index=True)
    team_id: UUID = Field(foreign_key="team.id", index=True)
    # Typed as ``Role`` for precise narrowing but persisted as a plain string
    # column; SQLModel cannot map a ``Literal`` alias to a column type itself.
    role: Role = Field(default="member", sa_type=String)


class Repository_Reference(SQLModel, table=True):  # noqa: N801
    """A reference to a source code repository on a hosting provider.

    A Repository_Reference records the ``host_url`` and the ``owner``/``name``
    pair that together identify a repository (its canonical URL matches
    ``https://github.com/{owner}/{name}``). A :class:`Paper` points at one of
    these when the paper's authors published accompanying code.

    SQLModel derives the ``repository_reference`` table name from the class
    name.
    """

    id: UUID = Field(default_factory=uuid_pk, primary_key=True)
    host_url: str
    owner: str
    name: str


class Paper(SQLModel, table=True):
    """A submitted paper and the metadata extracted from it.

    A Paper carries the opaque ``source_ref`` the submitter provided (a URL or
    identifier), the ``extracted_metadata`` the pipeline parses out of it (a
    JSONB document), and an optional link to the :class:`Repository_Reference`
    for any accompanying code. The repository reference is nullable: a paper may
    have no published code.

    SQLModel derives the ``paper`` table name from the class name.
    """

    id: UUID = Field(default_factory=uuid_pk, primary_key=True)
    source_ref: str
    extracted_metadata: dict[str, Any] = Field(
        default_factory=dict, sa_column=Column(JSONB, nullable=False)
    )
    repository_reference_id: UUID | None = Field(
        default=None, foreign_key="repository_reference.id", index=True
    )


class Project(SQLModel, table=True):
    """A team-owned reproduction effort for a single :class:`Paper`.

    A Project belongs to exactly one owning Team (``team_id``), targets one
    ``paper_id``, and records the User who submitted it (``created_by_user_id``,
    the attribution required by Req 11.1). Its ``visibility`` defaults to
    ``private`` (Req 11.2) and its ``status`` tracks the reproduction pipeline;
    both are typed as their :data:`Visibility`/:data:`ProjectStatus` ``Literal``
    aliases for precise narrowing but persisted as plain ``str`` columns.

    ``repo_url`` holds the repository the agent acquires or creates;
    ``error_message`` is set when the Project ``failed`` and ``rejection_reason``
    when it was ``rejected`` for a capability gap. Free-form ``metadata`` is a
    JSONB document stored under the ``metadata`` column but exposed as the
    ``project_metadata`` attribute, since SQLModel reserves the ``metadata``
    name on model classes.

    SQLModel derives the ``project`` table name from the class name.
    """

    id: UUID = Field(default_factory=uuid_pk, primary_key=True)
    name: str
    team_id: UUID = Field(foreign_key="team.id", index=True)
    paper_id: UUID = Field(foreign_key="paper.id", index=True)
    created_by_user_id: UUID = Field(foreign_key="user.id", index=True)
    # Typed as the ``Literal`` aliases for narrowing but persisted as plain
    # string columns; SQLModel cannot map a ``Literal`` alias to a column type.
    visibility: Visibility = Field(default="private", sa_type=String)
    status: ProjectStatus = Field(default="submitted", sa_type=String)
    repo_url: str | None = None
    error_message: str | None = None
    rejection_reason: str | None = None
    # ``metadata`` is reserved by SQLModel, so the Python attribute is
    # ``project_metadata`` while the DB column keeps the ``metadata`` name.
    project_metadata: dict[str, Any] = Field(
        default_factory=dict, sa_column=Column("metadata", JSONB, nullable=False)
    )
    created_at: datetime = Field(default_factory=utc_now)
