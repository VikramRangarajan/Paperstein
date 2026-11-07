"""Shared predicate-aware query primitives for the in-memory fake sessions.

The backend has three in-memory ``FakeSession`` stand-ins that let the suite run
DB-free (there is no local Postgres): the orchestrator unit fake
(:mod:`tests.test_orchestrator`), the queue unit fake (:mod:`tests.test_queue`),
and the black-box end-to-end fake (:mod:`tests.e2e_support`). Each must serve the
ORM ``select(...)`` queries the production code issues *faithfully* — returning
only the rows that satisfy the statement's ``WHERE`` predicate — so that a
security-relevant scoping filter (notably the internal route's
``select(Experiment).where(Experiment.id == ..., Experiment.project_id == ...)``
experiment-scoping-by-project conjunction, a trust boundary per Req 17.3/17.4)
is actually exercised locally rather than silently ignored.

This module is the single source of that predicate logic so the three fakes
cannot drift apart: :func:`equality_predicates` introspects the ``WHERE`` clause,
:func:`filter_rows` applies it, and :class:`FakeResult` / :class:`FakeScalars`
mirror the tiny slice of the async ``Result`` API the production code touches
(``.scalars().all()`` / ``.scalars().first()``). The session *model* itself
(identity map, ``expire_on_commit`` staleness, commit/refresh semantics) stays in
each fake, because those semantics intentionally differ between the fakes.
"""

from __future__ import annotations


def equality_predicates(whereclause: object) -> list[tuple[str, object]]:
    """Return the ``(column_key, value)`` equalities of a ``WHERE`` clause.

    Handles the two shapes the production queries use: a single ``col == value``
    comparison, and a conjunction of such comparisons (SQLAlchemy's ``and_`` /
    multiple positional ``.where(...)`` args, e.g. the internal route's
    ``(Experiment.id, Experiment.project_id)`` scoping lookup). The conjunction
    exposes its operands as ``clauses``; a lone comparison has none, so it is
    wrapped in a one-element list and handled by the same code path.
    """
    clauses = getattr(whereclause, "clauses", None)
    comparisons = clauses if clauses is not None else [whereclause]
    return [(cmp.left.key, cmp.right.value) for cmp in comparisons]


def filter_rows(rows: list[object], whereclause: object) -> list[object]:
    """Return only the ``rows`` matching *every* equality predicate in ``whereclause``.

    This is the faithful ``WHERE`` evaluation shared by all three fake sessions:
    a row is kept only when it equals the compared value on each column named by
    the clause, so a conjunction (e.g. ``id == x AND project_id == y``) drops a
    row that matches one predicate but not the other — exactly the behaviour a
    real database would exhibit, and the reason a mis-scoped query now fails a
    test instead of passing against the whole table.
    """
    predicates = equality_predicates(whereclause)
    return [
        row for row in rows if all(getattr(row, column) == value for column, value in predicates)
    ]


class FakeResult:
    """A minimal stand-in for an async ``Result`` yielding scalar rows."""

    def __init__(self, rows: list[object]) -> None:
        self._rows = rows

    def scalars(self) -> FakeScalars:
        return FakeScalars(self._rows)

    def all(self) -> list[object]:
        """Return the rows directly, for a joined column-select's ``result.all()``."""
        return self._rows


class FakeScalars:
    def __init__(self, rows: list[object]) -> None:
        self._rows = rows

    def all(self) -> list[object]:
        return self._rows

    def first(self) -> object | None:
        return self._rows[0] if self._rows else None
