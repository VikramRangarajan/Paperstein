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
