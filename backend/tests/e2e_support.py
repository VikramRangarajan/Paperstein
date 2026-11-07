"""Shared in-memory DB fake for the black-box end-to-end pipeline tests (Task 18.1).

The end-to-end tests in :mod:`tests.test_e2e_pipeline` drive the backend only
through its public ``/api`` HTTP surface, so three *different* database sessions
must all see the same rows: the request-path session the submission/retrieval
routes open through the :func:`app.db.get_session` dependency, the orchestrator's
own session opened through :func:`app.db.get_session_factory`, and the one the
experiment queue consumer opens per run through that same factory. This module
provides the one in-memory store they share, modelled closely on the
identity-map fake the orchestrator/queue unit tests already use so the same
cross-session semantics (``expire_on_commit=False``: a committed row is invisible
to another session until it ``refresh``\\ es) are exercised without Postgres.

Deliberately a self-contained support module rather than a refactor of the
existing ``test_orchestrator.py`` / ``test_queue.py`` fakes: those stores key a
smaller set of entities and refactoring them risks their coverage, whereas the
black-box path additionally needs ``User``/``Team``/``Membership`` rows so the
member guard authorises the submission. It keys every entity the public routes
and the real pipeline touch end to end.

The DB itself is the only faked layer below the HTTP boundary (there is no local
Postgres); every seam *between* the HTTP boundary and the response — the routes,
``launch_pipeline``, the orchestrator DAG, the ``ExperimentQueue``, the status
machine, ``verify.reproduced`` and report persistence — runs as the real code
under test. Real SQL/constraints are exercised in CI's Postgres 17 run.
"""

from __future__ import annotations

import copy
from types import TracebackType
from uuid import UUID

from app.models import (
    AgentSession,
    Analysis_Result,
    Experiment,
    ExperimentRun,
    Fix_Record,
    KB_Edge,
    KB_Node,
    Knowledge_Base,
    Membership,
    Paper,
    Project,
    Report,
    Repository_Reference,
    Team,
    User,
)
from tests.fake_session import FakeResult, filter_rows

# Entity types that participate in the identity-map / backing-store model: they
# are the canonical persisted rows a session flushes its own copies onto and
# reloads from. The remaining types (Analysis_Result / Fix_Record / AgentSession)
# are append-only "persisted" lists a test can assert against directly.
_KEYED: tuple[type, ...] = (
    User,
    Team,
    Membership,
    Project,
    Paper,
    Experiment,
    Repository_Reference,
    ExperimentRun,
    Report,
    Knowledge_Base,
    KB_Node,
    KB_Edge,
)


class Store:
    """The one shared backing "DB" every fake session in a test reads and writes.

    Keyed rows (:data:`_KEYED`) are the persisted canonical instances that
    sessions flush their own copies onto and reload from; each is a distinct
    object from any session's identity-mapped instance, so one session's commit
    is invisible to another session until that session :meth:`FakeSession.refresh`\\ es
    (mirroring ``expire_on_commit=False``). The append-only lists hold the
    list-only rows so a test can assert what was persisted.
    """

    def __init__(self) -> None:
        self.users: dict[UUID, User] = {}
        self.teams: dict[UUID, Team] = {}
        self.memberships: dict[UUID, Membership] = {}
        self.projects: dict[UUID, Project] = {}
        self.papers: dict[UUID, Paper] = {}
        self.experiments: dict[UUID, Experiment] = {}
        self.repositories: dict[UUID, Repository_Reference] = {}
        self.runs: dict[UUID, ExperimentRun] = {}
        self.reports: dict[UUID, Report] = {}
        self.knowledge_bases: dict[UUID, Knowledge_Base] = {}
        self.kb_nodes: dict[UUID, KB_Node] = {}
        self.kb_edges: dict[UUID, KB_Edge] = {}
        self.analyses: list[Analysis_Result] = []
        self.fix_records: list[Fix_Record] = []
        self.agent_sessions: list[AgentSession] = []

    def table(self, model: type) -> dict[UUID, object]:
        """Return the keyed backing table for ``model``."""
        tables: dict[type, dict[UUID, object]] = {
            User: self.users,  # type: ignore[dict-item]
            Team: self.teams,  # type: ignore[dict-item]
            Membership: self.memberships,  # type: ignore[dict-item]
            Project: self.projects,  # type: ignore[dict-item]
            Paper: self.papers,  # type: ignore[dict-item]
            Experiment: self.experiments,  # type: ignore[dict-item]
            Repository_Reference: self.repositories,  # type: ignore[dict-item]
            ExperimentRun: self.runs,  # type: ignore[dict-item]
            Report: self.reports,  # type: ignore[dict-item]
            Knowledge_Base: self.knowledge_bases,  # type: ignore[dict-item]
            KB_Node: self.kb_nodes,  # type: ignore[dict-item]
            KB_Edge: self.kb_edges,  # type: ignore[dict-item]
        }
        return tables[model]

    def rows(self, model: type) -> list[object]:
        """Return every persisted row of ``model`` for a ``select`` query.

        Serves both the keyed tables (:data:`_KEYED`, via :meth:`table`) and the
        append-only list entities (``Fix_Record`` is the one the public retrieval
        route queries with ``select`` for a ``completed`` Project; the others are
        asserted against directly).
        """
        lists: dict[type, list[object]] = {
            Analysis_Result: self.analyses,  # type: ignore[dict-item]
            Fix_Record: self.fix_records,  # type: ignore[dict-item]
            AgentSession: self.agent_sessions,  # type: ignore[dict-item]
        }
        if model in lists:
            return list(lists[model])
        return list(self.table(model).values())


def _sync_state(dst: object, src: object) -> None:
    """Copy ``src``'s field state onto ``dst`` in place (a flush / reload step).

    Mirrors how a flush writes a session instance's attributes to the row and how
    ``refresh`` reloads a row's attributes onto an instance: it overwrites the
    target's ``__dict__`` with a deep copy of the source's, so mutable members
    (``metrics`` / ``project_metadata``) are never aliased between the two
    distinct objects and a later mutation on one side cannot leak to the other.
    """
    dst.__dict__.clear()
    dst.__dict__.update(copy.deepcopy(src.__dict__))


class FakeSession:
    """A fake async session with its own identity map over a shared :class:`Store`.

    Models SQLAlchemy's per-session identity map plus ``expire_on_commit=False``:
    ``add`` / ``get`` cache a session-local instance keyed by ``(type, id)``,
    ``commit`` flushes each cached keyed instance onto a *distinct* backing row in
    the store, and ``get`` returns the cached instance on a repeat lookup (never
    silently picking up another session's committed changes). Only :meth:`refresh`
    reloads a cached instance from the backing store, so the orchestrator's stale
    post-enqueue run instance is corrected only when the real code explicitly
    refreshes it — exactly the production topology the black-box test must honour.
    List-only rows are appended to the store on ``add``.

    Supports the whole surface the routes, deps, orchestrator, queue, enqueue and
    report code exercise: ``get``, ``add``, ``commit``, ``rollback``, ``refresh``
    and ``execute(select(...))`` with a single ``col == value`` (or two
    ``and_``-ed equalities) ``WHERE`` clause.
    """

    def __init__(self, store: Store) -> None:
        self._store = store
        self._identity: dict[tuple[type, UUID], object] = {}
        self._pending: set[tuple[type, UUID]] = set()

    async def __aenter__(self) -> FakeSession:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        return None

    async def get(self, model: type, ident: UUID) -> object | None:
        key = (model, ident)
        cached = self._identity.get(key)
        if cached is not None:
            # Return this session's own instance; do NOT pick up another
            # session's committed state without an explicit refresh.
            return cached
        backing = self._store.table(model).get(ident)
        if backing is None:
            return None
        local = copy.deepcopy(backing)
        self._identity[key] = local
        return local

    def add(self, obj: object) -> None:
        if isinstance(obj, Analysis_Result):
            if obj not in self._store.analyses:
                self._store.analyses.append(obj)
        elif isinstance(obj, Fix_Record):
            if obj not in self._store.fix_records:
                self._store.fix_records.append(obj)
        elif isinstance(obj, AgentSession):
            if obj not in self._store.agent_sessions:
                self._store.agent_sessions.append(obj)
        else:
            key = (type(obj), obj.id)  # type: ignore[attr-defined]
            self._identity[key] = obj
            # Mark dirty so commit flushes it. Like SQLAlchemy, a session only
            # writes the rows it is tracking and never re-flushes another
            # session's row it merely read, so one session cannot clobber
            # another's committed state with a stale instance.
            self._pending.add(key)

    async def delete(self, obj: object) -> None:
        # Remove a keyed row from both the identity map and the backing store so
        # a committed delete is visible to later queries. List-only entities are
        # removed from their Store list. Mirrors ``session.delete`` + flush.
        if isinstance(obj, (Analysis_Result, Fix_Record, AgentSession)):
            lists: dict[type, list[object]] = {
                Analysis_Result: self._store.analyses,  # type: ignore[dict-item]
                Fix_Record: self._store.fix_records,  # type: ignore[dict-item]
                AgentSession: self._store.agent_sessions,  # type: ignore[dict-item]
            }
            backing_list = lists[type(obj)]
            if obj in backing_list:
                backing_list.remove(obj)
            return
        key = (type(obj), obj.id)  # type: ignore[attr-defined]
        self._identity.pop(key, None)
        self._pending.discard(key)
        self._store.table(type(obj)).pop(obj.id, None)  # type: ignore[attr-defined]

    async def commit(self) -> None:
        # Flush only the instances added/modified since the last commit onto
        # their distinct backing rows, then clear the dirty set.
        for key in self._pending:
            model, ident = key
            obj = self._identity[key]
            backing = self._store.table(model)
            existing = backing.get(ident)
            if existing is None:
                backing[ident] = copy.deepcopy(obj)
            elif existing is not obj:
                _sync_state(existing, obj)
        self._pending.clear()

    async def rollback(self) -> None:
        # Drop the uncommitted changes this session was tracking so a failed
        # transaction leaves no partial data (the submission route's 500 path).
        for key in self._pending:
            self._identity.pop(key, None)
        self._pending.clear()

    async def refresh(self, obj: object) -> None:
        # Reload the instance's attributes from its backing row (re-query).
        backing = self._store.table(type(obj)).get(obj.id)  # type: ignore[attr-defined]
        if backing is not None and backing is not obj:
            _sync_state(obj, backing)

    async def execute(self, statement: object) -> FakeResult:
        # Serve the ORM ``select`` queries the deps/routes/report code issue. The
        # selected entity and the equality filter(s) are introspected off the
        # statement so the fake returns exactly the matching backing rows. A
        # ``WHERE`` may be a single ``col == value`` or two ``and_``-ed
        # equalities (the Membership lookup), evaluated by the shared
        # :func:`tests.fake_session.filter_rows` so the predicate is honoured
        # faithfully.
        entity = statement.column_descriptions[0]["entity"]  # type: ignore[attr-defined]
        rows = filter_rows(self._store.rows(entity), statement.whereclause)  # type: ignore[attr-defined]
        return FakeResult(rows)


class FakeSessionFactory:
    """Callable standing in for :func:`app.db.get_session_factory`'s factory.

    Every call yields a new :class:`FakeSession` over the same shared
    :class:`Store`, so the orchestrator's own session and each queue-consumer
    session see the rows the request-path session committed (and vice versa),
    exactly as separate Postgres sessions over one database would.
    """

    def __init__(self, store: Store) -> None:
        self._store = store

    def __call__(self) -> FakeSession:
        return FakeSession(self._store)
