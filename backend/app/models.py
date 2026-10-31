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
from typing import Literal
from uuid import UUID, uuid4

from sqlalchemy import String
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
