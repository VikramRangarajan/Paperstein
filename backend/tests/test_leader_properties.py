"""Property-based test for Property 3: exactly one leader per team (Task 5.3).

Feature: backend-systems-design, Property 3: Exactly one leader per team.

Property 3 (design.md, validates Req 10.1 and 10.3): "For any Team at any point
after creation, there is exactly one Membership with Role ``leader`` for that
Team."

This is the strongest black-box form of the invariant: rather than asserting it
on hand-constructed rows, it *drives the real code that creates Teams and their
leader Memberships* and then checks the invariant over exactly the rows that
production code wrote. For a Hypothesis-generated sequence of team creations --
each made by one of several seeded Users, with a Unicode / boundary-length name
-- the test POSTs through the public ``/api`` surface to the REAL team-creation
route (:func:`app.routes.teams.create_team`, which in one transaction writes a
:class:`~app.models.Team`, exactly one ``leader`` :class:`~app.models.Membership`
for the acting User, and one :class:`~app.models.Knowledge_Base`) and then
asserts, across ALL Teams in the store:

* every created Team has exactly one Membership with Role ``leader`` (count ==
  1, never 0, never > 1);
* that leader Membership's ``user_id`` resolves to an existing seeded User; and
* each individual creation attributed its leader to the acting User who made
  that specific request (tracked as an expected ``team_id -> acting_user_id``
  mapping while the sequence is driven).

The ONLY production path that creates Teams / Memberships / leaders today is
``POST /api/teams``, so the property is scoped to sequences of real team
creations. There is no membership-change route in production yet (Req 10.4's
membership mutation is a future task); that dimension of Property 3 will be
added here once such a route exists. The test deliberately does not fabricate or
directly insert Membership rows to simulate membership changes, which would test
hand-built data rather than production code.

The suite runs DB-free (there is no local Postgres): a small in-memory
:class:`Store` holds the seeded Users and the rows the route writes, and a fake
async session serves the ``get_current_user`` lookup (honouring the ``WHERE``
filter through the shared :func:`tests.fake_session.filter_rows`) and the
route's ``add``/``commit``. The real SQL runs only against the Postgres service
container in CI. Each Hypothesis example runs under a fresh event loop via
``asyncio.run`` with ``max_examples=100``, keeping generation outside event-loop
concerns and every example deterministic.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator
from uuid import UUID

import httpx2
from hypothesis import given, settings
from hypothesis import strategies as st

from app.db import get_session
from app.main import app
from app.models import Knowledge_Base, Membership, Team, User
from app.security import create_access_token
from tests.auth_helpers import bearer, make_user
from tests.fake_session import FakeResult, filter_rows

# ---------------------------------------------------------------------------
# Input strategies
# ---------------------------------------------------------------------------
# A Team ``name`` is a non-empty string. Exercise Unicode and the lower length
# boundary, excluding NUL and surrogate codepoints: the value is JSON-encoded
# as UTF-8 over HTTP, which cannot encode lone surrogates.
_name_strategy = st.text(
    alphabet=st.characters(blacklist_characters="\x00", blacklist_categories=("Cs",)),
    min_size=1,
    max_size=64,
)


@st.composite
def _creations(draw: st.DrawFn) -> list[tuple[int, str]]:
    """Build a sequence of ``(acting_user_index, team_name)`` creations.

    Each element describes one ``POST /api/teams`` call: which seeded User makes
    it (an index later clamped to the seeded range) and the Team name to send.
    The sequence is non-empty so every example drives at least one real
    creation.
    """
    count = draw(st.integers(min_value=1, max_value=6))
    return [
        (draw(st.integers(min_value=0, max_value=5)), draw(_name_strategy)) for _ in range(count)
    ]


# ---------------------------------------------------------------------------
# DB-free in-memory harness (mirrors tests.test_teams, driven per example)
# ---------------------------------------------------------------------------
class Store:
    """The in-memory backing store the fake session reads and writes.

    ``users`` is seeded so ``get_current_user`` can resolve the acting User;
    ``teams``, ``memberships`` and ``knowledge_bases`` collect the rows the route
    persists so the property can assert over exactly what production code wrote.
    """

    def __init__(self) -> None:
        self.users: list[User] = []
        self.teams: list[Team] = []
        self.memberships: list[Membership] = []
        self.knowledge_bases: list[Knowledge_Base] = []

    def rows(self, model: type) -> list[object]:
        """Return the stored rows of ``model`` for a ``select`` query."""
        tables: dict[type, list[object]] = {
            User: list(self.users),
            Team: list(self.teams),
            Membership: list(self.memberships),
            Knowledge_Base: list(self.knowledge_bases),
        }
        return tables[model]


class FakeSession:
    """A fake async session over a shared :class:`Store`.

    ``execute`` serves the ``select(User).where(...)`` lookup
    :func:`app.deps.get_current_user` issues, honouring the ``WHERE`` predicate
    through :func:`tests.fake_session.filter_rows`. ``add`` buffers the route's
    pending rows and ``commit`` flushes them into the store; ``rollback`` drops
    the buffer so a failed transaction leaves no partial rows.
    """

    def __init__(self, store: Store) -> None:
        self._store = store
        self._pending: list[object] = []

    async def __aenter__(self) -> FakeSession:
        return self

    async def __aexit__(self, *exc: object) -> None:
        return None

    async def execute(self, statement: object) -> FakeResult:
        entity = statement.column_descriptions[0]["entity"]  # type: ignore[attr-defined]
        rows = filter_rows(self._store.rows(entity), statement.whereclause)  # type: ignore[attr-defined]
        return FakeResult(rows)

    def add(self, obj: object) -> None:
        self._pending.append(obj)

    async def commit(self) -> None:
        for obj in self._pending:
            if isinstance(obj, Team):
                self._store.teams.append(obj)
            elif isinstance(obj, Membership):
                self._store.memberships.append(obj)
            elif isinstance(obj, Knowledge_Base):
                self._store.knowledge_bases.append(obj)
        self._pending.clear()

    async def rollback(self) -> None:
        self._pending.clear()


def _override_session(session: FakeSession):
    """Build a ``get_session`` override yielding the given fake session."""

    async def _dependency() -> AsyncGenerator[FakeSession]:
        yield session

    return _dependency


def _client() -> httpx2.AsyncClient:
    """An in-process httpx2 client speaking to the real ASGI ``app``."""
    transport = httpx2.ASGITransport(app=app)
    return httpx2.AsyncClient(transport=transport, base_url="http://testserver")


def _seed_users(store: Store, count: int) -> list[tuple[UUID, str]]:
    """Seed ``count`` distinct Users, each with a unique bearer token.

    Returns a list of ``(user_id, token)`` pairs. Seeding several Users lets an
    example attribute each creation to any one of them, varying the acting User
    across generated cases so the per-creation attribution check is meaningful.
    """
    seeded: list[tuple[UUID, str]] = []
    for index in range(count):
        user = make_user(name=f"User {index}", username=f"prop3-{index}")
        store.users.append(user)
        seeded.append((user.id, create_access_token(user.id)))
    return seeded


# ---------------------------------------------------------------------------
# Property 3
# ---------------------------------------------------------------------------
@settings(max_examples=100)
@given(
    creations=_creations(),
    user_count=st.integers(min_value=1, max_value=4),
)
def test_property3_exactly_one_leader_per_team(
    creations: list[tuple[int, str]], user_count: int
) -> None:
    """Every Team the route creates has exactly one leader, attributed correctly.

    For a Hypothesis-generated sequence of team creations made by one of several
    seeded Users, drive the REAL team-creation route through the public ``/api``
    surface once per creation, then assert the Property 3 invariant across ALL
    Teams in the store:

    * every created Team has exactly one Membership with Role ``leader``;
    * that leader Membership's ``user_id`` is an existing seeded User; and
    * each creation attributed its leader to the acting User who made that
      request (checked against the expected ``team_id -> acting_user_id`` map).

    The event loop is fresh per example (``asyncio.run``) so generation stays
    outside event-loop concerns and each example is deterministic.
    """

    async def _drive() -> None:
        store = Store()
        session = FakeSession(store)
        users = _seed_users(store, user_count)
        seeded_user_ids = {user_id for user_id, _ in users}

        # Track the expected leader attribution per created Team as the sequence
        # is driven, so the invariant can be checked against the acting User of
        # each specific request rather than the store in aggregate.
        expected_leader: dict[UUID, UUID] = {}

        app.dependency_overrides[get_session] = _override_session(session)
        try:
            async with _client() as client:
                for user_index, name in creations:
                    # Clamp the generated index to the seeded range so any valid
                    # seeded User can be the acting User.
                    acting_user_id, token = users[user_index % len(users)]
                    response = await client.post(
                        "/api/teams",
                        json={"name": name},
                        headers=bearer(token),
                    )
                    assert response.status_code == 201
                    body = response.json()
                    assert body["name"] == name
                    team_id = UUID(body["id"])
                    assert team_id not in expected_leader
                    expected_leader[team_id] = acting_user_id
        finally:
            app.dependency_overrides.clear()

        # The route created exactly one Team per request in the sequence.
        assert len(store.teams) == len(creations)
        assert {team.id for team in store.teams} == set(expected_leader)

        # Core invariant: for EVERY Team in the store there is exactly one
        # ``leader`` Membership, whose User is an existing seeded User, and that
        # leader is the acting User who created that specific Team.
        for team in store.teams:
            leaders = [
                membership
                for membership in store.memberships
                if membership.team_id == team.id and membership.role == "leader"
            ]
            assert len(leaders) == 1
            leader = leaders[0]
            assert leader.user_id in seeded_user_ids
            assert leader.user_id == expected_leader[team.id]

        # Reinforce the one-transaction bootstrap: exactly one Knowledge_Base per
        # created Team (the leader-count invariant above remains primary).
        kb_counts: dict[UUID, int] = {}
        for kb in store.knowledge_bases:
            kb_counts[kb.team_id] = kb_counts.get(kb.team_id, 0) + 1
        assert kb_counts == {team.id: 1 for team in store.teams}

    asyncio.run(_drive())
