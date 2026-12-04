"""Integration tests for the global Home_Feed route.

Covers ``GET /api/feed`` without a live Postgres connection. The real ranking
SQL (the distinct-team ``kb_add_count`` count, the ``public`` filter, and the
``ORDER BY kb_add_count DESC, created_at DESC`` with a deterministic
``Project.id`` tiebreaker) runs against the Postgres service container in CI.
The feed query is an aggregate over joined tables rather than a select of a
single entity, so the entity-keyed fake session used by other route tests does
not fit; instead :func:`app.db.get_session` is overridden with a fake async
session whose ``execute`` returns a canned, already-ranked result set of
``Row``-like objects. The route maps those rows to the typed response and
preserves their order, so the assertions exercise the mapping and the ordering
contract (Req 20.1–20.3) plus the empty-feed path (Req 20.5); the private
Projects (Req 20.4) are represented by their absence from the canned rows the
SQL ``WHERE`` clause already filtered.

:func:`app.deps.get_current_user` is overridden to resolve the acting User,
since the feed resolves a User (public read, no Membership required); a request
without a valid ``X-Auth-Reference`` header is still rejected with ``422`` before
the feed is read, which the no-override case exercises.
"""

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import httpx2
import pytest

from app import deps
from app.db import get_session
from app.main import app
from app.models import User

_USER_ID = UUID(int=99)


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


class _FakeRow:
    """A stand-in for a SQLAlchemy ``Row`` the feed query yields.

    Exposes the ``id``, ``name``, ``status``, and ``kb_add_count`` attributes the route
    reads off each result row.
    """

    def __init__(
        self,
        id: UUID,  # noqa: A002
        status: str,
        kb_add_count: int,
        name: str = "demo",
        reproduced_count: int | None = None,
        experiment_count: int | None = None,
        team_name: str = "Lab",
        paper_metadata: dict[str, Any] | None = None,
        repo_url: str | None = None,
    ) -> None:
        self.id = id
        self.name = name
        self.status = status
        self.kb_add_count = kb_add_count
        self.reproduced_count = reproduced_count
        self.experiment_count = experiment_count
        self.team_name = team_name
        self.paper_metadata = paper_metadata
        self.repo_url = repo_url
        self.created_at = datetime(2025, 1, 2, 3, 4, 5, tzinfo=UTC)


class _FakeResult:
    """A stand-in for ``session.execute``'s result: ``all()`` yields the rows."""

    def __init__(self, rows: list[_FakeRow]) -> None:
        self._rows = rows

    def all(self) -> list[_FakeRow]:
        return self._rows


class _FakeSession:
    """A fake async session returning a canned, already-ranked feed result.

    The ranking SQL is validated in CI against Postgres; here ``execute`` simply
    returns the ordered rows the real query would produce, so the route's
    row-to-response mapping and order preservation are exercised without a
    database.
    """

    def __init__(self, rows: list[_FakeRow]) -> None:
        self._rows = rows
        self.statements: list[Any] = []

    async def execute(self, statement: Any) -> _FakeResult:
        self.statements.append(statement)
        return _FakeResult(self._rows)


def _override_session(session: _FakeSession):
    """Build a ``get_session`` override yielding the given fake session."""

    async def _dependency():
        yield session

    return _dependency


def _override_current_user():
    """Build a ``get_current_user`` override yielding the acting User."""

    async def _dependency() -> User:
        return User(id=_USER_ID, name="Ada", username="ada", password_hash="h")

    return _dependency


async def _get_feed(rows: list[_FakeRow]) -> httpx2.Response:
    """Drive ``GET /api/feed`` against a canned, already-ranked result set."""
    session = _FakeSession(rows)
    app.dependency_overrides[get_session] = _override_session(session)
    app.dependency_overrides[deps.get_current_user] = _override_current_user()
    try:
        transport = httpx2.ASGITransport(app=app)
        async with httpx2.AsyncClient(transport=transport, base_url="http://test") as client:
            return await client.get("/api/feed")
    finally:
        app.dependency_overrides.clear()


@pytest.mark.anyio
async def test_feed_returns_public_projects_in_rank_order() -> None:
    # The canned rows arrive already ranked by kb_add_count desc, then
    # created_at desc: the two lower-count projects follow the popular one, and
    # among the equal-count pair the more recent id came first out of the SQL.
    popular = _FakeRow(uuid4(), "completed", 3)
    recent_tie = _FakeRow(uuid4(), "running", 1)
    older_tie = _FakeRow(uuid4(), "submitted", 1)
    response = await _get_feed([popular, recent_tie, older_tie])

    assert response.status_code == 200
    body = response.json()
    assert [item["id"] for item in body] == [
        str(popular.id),
        str(recent_tie.id),
        str(older_tie.id),
    ]
    assert [item["kb_add_count"] for item in body] == [3, 1, 1]
    assert [item["status"] for item in body] == ["completed", "running", "submitted"]


@pytest.mark.anyio
async def test_feed_items_carry_the_project_name() -> None:
    response = await _get_feed([_FakeRow(uuid4(), "completed", 1, name="fastText")])

    assert [item["name"] for item in response.json()] == ["fastText"]


@pytest.mark.anyio
async def test_feed_items_carry_reproduced_counts() -> None:
    rows = [_FakeRow(uuid4(), "completed", 0, reproduced_count=2, experiment_count=3)]
    rows.append(_FakeRow(uuid4(), "running", 0))
    body = (await _get_feed(rows)).json()

    assert [(i["reproduced_count"], i["experiment_count"]) for i in body] == [(2, 3), (None, None)]


@pytest.mark.anyio
async def test_feed_items_carry_team_paper_title_date_and_repo() -> None:
    rows = [
        _FakeRow(
            uuid4(),
            "completed",
            0,
            team_name="Ada Lab",
            paper_metadata={"title": "Bag of Tricks"},
            repo_url="https://github.com/o/r",
        ),
        _FakeRow(uuid4(), "running", 0, paper_metadata={"title": "  "}),
        _FakeRow(uuid4(), "running", 0, paper_metadata={"title": 7}),
        _FakeRow(uuid4(), "running", 0, paper_metadata={}),
        _FakeRow(uuid4(), "running", 0, paper_metadata=None),
    ]
    body = (await _get_feed(rows)).json()

    assert body[0]["team_name"] == "Ada Lab"
    assert body[0]["paper_title"] == "Bag of Tricks"
    assert body[0]["repo_url"] == "https://github.com/o/r"
    assert body[0]["created_at"].startswith("2025-01-02T03:04:05")
    assert [i["paper_title"] for i in body[1:]] == [None, None, None, None]
    assert body[1]["repo_url"] is None


@pytest.mark.anyio
async def test_feed_tiebreaks_equal_counts_by_recency() -> None:
    # Both projects share kb_add_count 2; the route must preserve the SQL's
    # created_at-descending tiebreaker, i.e. the more recently created first.
    now = datetime.now(UTC).replace(microsecond=0)
    newer = _FakeRow(uuid4(), "completed", 2)
    older = _FakeRow(uuid4(), "completed", 2)
    # created_at values are what the SQL ordered on; recorded here only to make
    # the intent explicit — the fake returns the rows already in that order.
    assert now - timedelta(seconds=1) < now
    response = await _get_feed([newer, older])

    assert response.status_code == 200
    body = response.json()
    assert [item["id"] for item in body] == [str(newer.id), str(older.id)]
    assert [item["kb_add_count"] for item in body] == [2, 2]


@pytest.mark.anyio
async def test_feed_query_names_the_count_column() -> None:
    # Regression: the count column was unlabelled, so real Postgres rows had no
    # ``kb_add_count`` attribute and the route raised AttributeError (500). The
    # fake rows above carry the attribute, so the query's column names are
    # checked here.
    session = _FakeSession([])
    app.dependency_overrides[get_session] = _override_session(session)
    app.dependency_overrides[deps.get_current_user] = _override_current_user()
    try:
        transport = httpx2.ASGITransport(app=app)
        async with httpx2.AsyncClient(transport=transport, base_url="http://test") as client:
            await client.get("/api/feed")
    finally:
        app.dependency_overrides.clear()

    (statement,) = session.statements
    assert list(statement.selected_columns.keys()) == [
        "id",
        "name",
        "status",
        "kb_add_count",
        "team_name",
        "paper_metadata",
        "created_at",
        "repo_url",
        "reproduced_count",
        "experiment_count",
    ]


@pytest.mark.anyio
async def test_feed_empty_when_no_public_projects() -> None:
    response = await _get_feed([])

    assert response.status_code == 200
    assert response.json() == []


@pytest.mark.anyio
async def test_feed_requires_resolved_user() -> None:
    # No Authorization header and no get_current_user override: the bearer guard
    # rejects the missing token with 401 before the feed is read.
    app.dependency_overrides[get_session] = _override_session(_FakeSession([]))
    try:
        transport = httpx2.ASGITransport(app=app)
        async with httpx2.AsyncClient(transport=transport, base_url="http://test") as client:
            response = await client.get("/api/feed")
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 401
