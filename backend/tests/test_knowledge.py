"""Integration tests for the Knowledge Base add and search routes (Task 19.2/19.3).

Covers ``POST /api/teams/{team_id}/knowledge/papers`` and
``POST /api/teams/{team_id}/knowledge/search`` without a live Postgres
connection. A :class:`KB_Node` carries a pgvector ``Vector`` embedding column
that CI's Postgres (no pgvector extension) could not persist, so every test here
is strictly DB-free: an in-memory :class:`_Store` holds the seeded rows and the
rows the routes stage, a :class:`_FakeSession` serves the ``select`` lookups
(honouring the ``WHERE`` predicate through :func:`tests.fake_session.filter_rows`)
and buffers ``add``/``commit``/``rollback``, and the EmbeddingService / EdgeBuilder
seams are substituted with :class:`~tests.fakes.FakeEmbeddingService` /
:class:`~tests.fakes.FakeEdgeBuilder` through :mod:`app.pipeline.providers`,
reset in teardown. The real SQL, the pgvector column, and the feed's distinct-team
``GROUP BY`` ranking run against the Postgres service container in CI.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator, Generator
from typing import Any
from uuid import UUID, uuid4

import httpx2
import pytest

from app import deps
from app.db import get_session
from app.main import app
from app.models import (
    KB_Edge,
    KB_Node,
    Knowledge_Base,
    Membership,
    Paper,
    Project,
)
from app.pipeline.providers import reset_providers, use_edge_builder, use_embedding_service
from app.routes import projects
from app.routes.knowledge import _cosine_similarity
from tests.fake_session import FakeResult, filter_rows
from tests.fakes import FakeEdgeBuilder, FakeEmbeddingService

_TEAM_ID = UUID(int=1)
_USER_ID = UUID(int=2)
_KB_ID = UUID(int=3)
_OTHER_TEAM_ID = UUID(int=11)
_OTHER_KB_ID = UUID(int=12)


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


class _Store:
    """The in-memory backing store the fake session reads and writes.

    ``knowledge_bases``/``projects``/``papers`` are seeded per test; ``kb_nodes``
    and ``kb_edges`` collect the rows a committed add stages so a test can assert
    exactly what was persisted. Keeping the KB per team lets a test model the
    distinct-team ``kb_add_count`` semantics (two teams adding the same paper
    yield two nodes under two distinct Knowledge_Base ``team_id``).
    """

    def __init__(self) -> None:
        self.knowledge_bases: list[Knowledge_Base] = []
        self.projects: list[Project] = []
        self.papers: list[Paper] = []
        self.kb_nodes: list[KB_Node] = []
        self.kb_edges: list[KB_Edge] = []

    def rows(self, model: type) -> list[object]:
        """Return the stored rows of ``model`` for a ``select`` query."""
        tables: dict[type, list[object]] = {
            Knowledge_Base: list(self.knowledge_bases),
            Project: list(self.projects),
            Paper: list(self.papers),
            KB_Node: list(self.kb_nodes),
            KB_Edge: list(self.kb_edges),
        }
        return tables[model]


class _FakeSession:
    """A fake async session over a shared :class:`_Store`.

    ``execute`` serves the routes' ``select`` lookups (Knowledge_Base by
    ``team_id``, Project by id, Paper by id, KB_Node by ``knowledge_base_id``),
    honouring the ``WHERE`` predicate through :func:`tests.fake_session.filter_rows`.
    ``add`` buffers staged rows and ``commit`` flushes KB_Nodes/KB_Edges/Papers
    into the store; ``rollback`` drops the buffer so a failed add leaves nothing.
    When ``commit_error`` is set, :meth:`commit` raises it to drive the ``500``
    rollback path.
    """

    def __init__(self, store: _Store, commit_error: Exception | None = None) -> None:
        self._store = store
        self._commit_error = commit_error
        self._pending: list[object] = []
        self.rolled_back = False

    async def execute(self, statement: Any) -> FakeResult:
        entity = statement.column_descriptions[0]["entity"]
        rows = filter_rows(self._store.rows(entity), statement.whereclause)
        return FakeResult(rows)

    def add(self, obj: object) -> None:
        self._pending.append(obj)

    async def commit(self) -> None:
        if self._commit_error is not None:
            raise self._commit_error
        for obj in self._pending:
            if isinstance(obj, KB_Node):
                self._store.kb_nodes.append(obj)
            elif isinstance(obj, KB_Edge):
                self._store.kb_edges.append(obj)
            elif isinstance(obj, Paper):
                self._store.papers.append(obj)
        self._pending.clear()

    async def rollback(self) -> None:
        self.rolled_back = True
        self._pending.clear()


def _override_session(session: _FakeSession):
    """Build a ``get_session`` override yielding the given fake session."""

    async def _dependency() -> AsyncGenerator[_FakeSession]:
        yield session

    return _dependency


def _override_membership():
    """Build a ``require_team_member`` override yielding the acting Membership."""

    async def _dependency() -> Membership:
        return Membership(id=uuid4(), user_id=_USER_ID, team_id=_TEAM_ID, role="member")

    return _dependency


@pytest.fixture
def seams() -> Generator[tuple[FakeEmbeddingService, FakeEdgeBuilder]]:
    """Register deterministic KB seams and reset them on teardown.

    Yields the registered :class:`~tests.fakes.FakeEmbeddingService` and
    :class:`~tests.fakes.FakeEdgeBuilder` so a test can assert the embed call and
    the edges the add staged, then :func:`reset_providers` clears both overrides.
    """
    embedding_service = FakeEmbeddingService()
    edge_builder = FakeEdgeBuilder()
    use_embedding_service(embedding_service)
    use_edge_builder(edge_builder)
    try:
        yield embedding_service, edge_builder
    finally:
        reset_providers()


def _store_with_team_kb() -> _Store:
    """Return a store seeded with exactly the acting Team's Knowledge_Base."""
    store = _Store()
    store.knowledge_bases.append(Knowledge_Base(id=_KB_ID, team_id=_TEAM_ID))
    return store


def _seed_papers_for_nodes(store: _Store) -> None:
    """Seed a Paper (``source_ref`` ``ref-<n>``) for every node lacking one."""
    known = {paper.id for paper in store.papers}
    for index, node in enumerate(store.kb_nodes):
        if node.paper_id not in known:
            store.papers.append(Paper(id=node.paper_id, source_ref=f"ref-{index}"))


async def _get(path: str, session: _FakeSession) -> httpx2.Response:
    """Drive a member-guarded KB GET against the given fake session."""
    app.dependency_overrides[get_session] = _override_session(session)
    app.dependency_overrides[deps.require_team_member] = _override_membership()
    try:
        transport = httpx2.ASGITransport(app=app)
        async with httpx2.AsyncClient(transport=transport, base_url="http://test") as client:
            return await client.get(path)
    finally:
        app.dependency_overrides.clear()


async def _post(path: str, session: _FakeSession, json: object) -> httpx2.Response:
    """Drive a member-guarded KB POST against the given fake session."""
    app.dependency_overrides[get_session] = _override_session(session)
    app.dependency_overrides[deps.require_team_member] = _override_membership()
    try:
        transport = httpx2.ASGITransport(app=app)
        async with httpx2.AsyncClient(transport=transport, base_url="http://test") as client:
            return await client.post(path, json=json)
    finally:
        app.dependency_overrides.clear()


@pytest.mark.anyio
async def test_add_via_public_project_id_adds_existing_paper_and_exposes_repo_url(
    seams: tuple[FakeEmbeddingService, FakeEdgeBuilder],
) -> None:
    embedding_service, edge_builder = seams
    store = _store_with_team_kb()
    paper = Paper(source_ref="arxiv:1234.5678")
    store.papers.append(paper)
    project = Project(
        name="public one",
        team_id=_OTHER_TEAM_ID,
        paper_id=paper.id,
        created_by_user_id=uuid4(),
        visibility="public",
        repo_url="https://github.com/acme/demo",
    )
    store.projects.append(project)
    session = _FakeSession(store)

    response = await _post(
        f"/api/teams/{_TEAM_ID}/knowledge/papers",
        session,
        {"public_project_id": str(project.id)},
    )

    assert response.status_code == 201
    body = response.json()
    # Exactly one KB_Node staged, referencing the public Project's EXISTING Paper
    # under the acting Team's KB (no new Paper was created).
    assert len(store.kb_nodes) == 1
    node = store.kb_nodes[0]
    assert node.paper_id == paper.id
    assert node.knowledge_base_id == _KB_ID
    assert store.papers == [paper]
    assert body["node_id"] == str(node.id)
    assert body["paper_id"] == str(paper.id)
    assert body["knowledge_base_id"] == str(_KB_ID)
    # The public Project's repo_url is surfaced on the add response (Req 14.4).
    assert body["repo_url"] == "https://github.com/acme/demo"
    # The embedding seam was driven with the Paper's source_ref text.
    assert embedding_service.texts == ["arxiv:1234.5678"]
    # The edge builder was invoked against the (empty) existing-node set.
    assert len(edge_builder.calls) == 1
    assert edge_builder.calls[0][1] == []


@pytest.mark.anyio
async def test_second_team_adding_same_paper_yields_distinct_team_kb_nodes(
    seams: tuple[FakeEmbeddingService, FakeEdgeBuilder],
) -> None:
    # A single shared store holds both teams' KBs and the one public paper.
    store = _Store()
    store.knowledge_bases.append(Knowledge_Base(id=_KB_ID, team_id=_TEAM_ID))
    store.knowledge_bases.append(Knowledge_Base(id=_OTHER_KB_ID, team_id=_OTHER_TEAM_ID))
    paper = Paper(source_ref="arxiv:0000.1111")
    store.papers.append(paper)
    project = Project(
        name="shared public",
        team_id=UUID(int=99),
        paper_id=paper.id,
        created_by_user_id=uuid4(),
        visibility="public",
    )
    store.projects.append(project)

    # Team one adds the public paper.
    session_one = _FakeSession(store)
    first = await _post(
        f"/api/teams/{_TEAM_ID}/knowledge/papers",
        session_one,
        {"public_project_id": str(project.id)},
    )
    assert first.status_code == 201

    # Team two adds the SAME paper; override the member guard to that team.
    async def _other_membership() -> Membership:
        return Membership(id=uuid4(), user_id=uuid4(), team_id=_OTHER_TEAM_ID, role="member")

    app.dependency_overrides[get_session] = _override_session(_FakeSession(store))
    app.dependency_overrides[deps.require_team_member] = _other_membership
    try:
        transport = httpx2.ASGITransport(app=app)
        async with httpx2.AsyncClient(transport=transport, base_url="http://test") as client:
            second = await client.post(
                f"/api/teams/{_OTHER_TEAM_ID}/knowledge/papers",
                json={"public_project_id": str(project.id)},
            )
    finally:
        app.dependency_overrides.clear()
    assert second.status_code == 201

    # Two KB_Nodes for the same Paper, under two KBs owned by distinct teams —
    # exactly the distinct-team count the home feed's kb_add_count ranks on.
    nodes_for_paper = [node for node in store.kb_nodes if node.paper_id == paper.id]
    assert len(nodes_for_paper) == 2
    kb_ids = {node.knowledge_base_id for node in nodes_for_paper}
    assert kb_ids == {_KB_ID, _OTHER_KB_ID}
    team_ids = {kb.team_id for kb in store.knowledge_bases if kb.id in kb_ids}
    assert team_ids == {_TEAM_ID, _OTHER_TEAM_ID}


@pytest.mark.anyio
async def test_add_via_source_ref_creates_new_paper_and_node(
    seams: tuple[FakeEmbeddingService, FakeEdgeBuilder],
) -> None:
    store = _store_with_team_kb()
    session = _FakeSession(store)

    response = await _post(
        f"/api/teams/{_TEAM_ID}/knowledge/papers",
        session,
        {"source_ref": "arxiv:5555.6666"},
    )

    assert response.status_code == 201
    # A brand-new Paper was created and a KB_Node staged for it under the team KB.
    assert len(store.papers) == 1
    assert store.papers[0].source_ref == "arxiv:5555.6666"
    assert len(store.kb_nodes) == 1
    node = store.kb_nodes[0]
    assert node.paper_id == store.papers[0].id
    assert node.knowledge_base_id == _KB_ID
    body = response.json()
    assert body["paper_id"] == str(store.papers[0].id)
    # The raw source_ref path exposes no project repo_url.
    assert body["repo_url"] is None


@pytest.mark.anyio
async def test_add_persists_edges_from_edge_builder(
    seams: tuple[FakeEmbeddingService, FakeEdgeBuilder],
) -> None:
    embedding_service, edge_builder = seams
    store = _store_with_team_kb()
    # Seed one existing node in the KB so the edge builder sees a non-empty set.
    existing = KB_Node(knowledge_base_id=_KB_ID, paper_id=uuid4(), embedding=[1.0, 0.0])
    store.kb_nodes.append(existing)
    # Pre-configure the edge builder to return one canned edge.
    canned_edge = KB_Edge(
        knowledge_base_id=_KB_ID,
        src_node_id=uuid4(),
        dst_node_id=existing.id,
        relationship="semantic",
        weight=0.9,
    )
    edge_builder.edges = [canned_edge]
    session = _FakeSession(store)

    response = await _post(
        f"/api/teams/{_TEAM_ID}/knowledge/papers",
        session,
        {"source_ref": "arxiv:7777.8888"},
    )

    assert response.status_code == 201
    assert response.json()["edge_count"] == 1
    # The canned edge was persisted and the edge builder recorded the new node
    # and the KB's existing node as its (node, existing) invocation.
    assert canned_edge in store.kb_edges
    assert len(edge_builder.calls) == 1
    new_node, existing_arg = edge_builder.calls[0]
    assert new_node.paper_id == store.papers[0].id
    assert existing_arg == [existing]
    # The embed seam recorded the add's text.
    assert embedding_service.texts == ["arxiv:7777.8888"]


@pytest.mark.anyio
async def test_add_via_private_project_is_forbidden(
    seams: tuple[FakeEmbeddingService, FakeEdgeBuilder],
) -> None:
    store = _store_with_team_kb()
    private = Project(
        name="private one",
        team_id=_OTHER_TEAM_ID,
        paper_id=uuid4(),
        created_by_user_id=uuid4(),
        visibility="private",
    )
    store.projects.append(private)
    session = _FakeSession(store)

    response = await _post(
        f"/api/teams/{_TEAM_ID}/knowledge/papers",
        session,
        {"public_project_id": str(private.id)},
    )

    assert response.status_code == 403
    assert response.json()["detail"] == "Project is not public"
    assert store.kb_nodes == []


@pytest.mark.anyio
async def test_add_via_unknown_project_is_not_found(
    seams: tuple[FakeEmbeddingService, FakeEdgeBuilder],
) -> None:
    store = _store_with_team_kb()
    session = _FakeSession(store)

    response = await _post(
        f"/api/teams/{_TEAM_ID}/knowledge/papers",
        session,
        {"public_project_id": str(uuid4())},
    )

    assert response.status_code == 404
    assert response.json()["detail"] == "Project not found"
    assert store.kb_nodes == []


@pytest.mark.anyio
async def test_add_via_public_project_without_paper_is_not_found(
    seams: tuple[FakeEmbeddingService, FakeEdgeBuilder],
) -> None:
    # A public project whose referenced Paper is missing from the store (a
    # dangling paper_id) yields 404 on the paper lookup.
    store = _store_with_team_kb()
    project = Project(
        name="dangling",
        team_id=_OTHER_TEAM_ID,
        paper_id=uuid4(),
        created_by_user_id=uuid4(),
        visibility="public",
    )
    store.projects.append(project)
    session = _FakeSession(store)

    response = await _post(
        f"/api/teams/{_TEAM_ID}/knowledge/papers",
        session,
        {"public_project_id": str(project.id)},
    )

    assert response.status_code == 404
    assert response.json()["detail"] == "Project paper not found"
    assert store.kb_nodes == []


@pytest.mark.anyio
@pytest.mark.parametrize(
    "body",
    [
        {},
        {"source_ref": "arxiv:1", "public_project_id": str(uuid4())},
    ],
)
async def test_add_request_validation_rejects_not_exactly_one(
    seams: tuple[FakeEmbeddingService, FakeEdgeBuilder], body: dict[str, str]
) -> None:
    store = _store_with_team_kb()
    session = _FakeSession(store)

    response = await _post(f"/api/teams/{_TEAM_ID}/knowledge/papers", session, body)

    assert response.status_code == 422
    assert store.kb_nodes == []


@pytest.mark.anyio
async def test_add_missing_team_kb_returns_500(
    seams: tuple[FakeEmbeddingService, FakeEdgeBuilder],
) -> None:
    # No Knowledge_Base seeded for the team: the defensive lookup raises 500.
    store = _Store()
    session = _FakeSession(store)

    response = await _post(
        f"/api/teams/{_TEAM_ID}/knowledge/papers",
        session,
        {"source_ref": "arxiv:1234.5678"},
    )

    assert response.status_code == 500
    assert response.json()["detail"] == "Team knowledge base not found"
    assert store.kb_nodes == []


@pytest.mark.anyio
async def test_add_persistence_failure_rolls_back_and_returns_500(
    seams: tuple[FakeEmbeddingService, FakeEdgeBuilder],
) -> None:
    store = _store_with_team_kb()
    session = _FakeSession(store, commit_error=RuntimeError("database is down"))

    response = await _post(
        f"/api/teams/{_TEAM_ID}/knowledge/papers",
        session,
        {"source_ref": "arxiv:1234.5678"},
    )

    assert response.status_code == 500
    assert response.json()["detail"] == "Failed to add the paper to the knowledge base"
    assert session.rolled_back is True
    # The rolled-back add left no KB_Node or Paper persisted.
    assert store.kb_nodes == []
    assert store.papers == []


@pytest.mark.anyio
async def test_search_ranks_nodes_by_semantic_relevance(
    seams: tuple[FakeEmbeddingService, FakeEdgeBuilder],
) -> None:
    embedding_service, _ = seams
    store = _store_with_team_kb()
    # The FakeEmbeddingService embeds "a" to a vector aligned with axis 0. Seed
    # a node whose embedding is aligned with axis 0 (close to the query "a") and
    # one aligned with axis 1 (orthogonal, so cosine similarity 0): the axis-0
    # node must rank first for the "a" query.
    close_node = KB_Node(
        knowledge_base_id=_KB_ID,
        paper_id=uuid4(),
        embedding=[5.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0],
    )
    far_node = KB_Node(
        knowledge_base_id=_KB_ID,
        paper_id=uuid4(),
        embedding=[0.0, 5.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0],
    )
    # A node with an all-zero embedding scores 0.0 via the zero-magnitude guard,
    # never spuriously matching.
    zero_node = KB_Node(
        knowledge_base_id=_KB_ID,
        paper_id=uuid4(),
        embedding=[0.0] * 8,
    )
    store.kb_nodes.extend([far_node, zero_node, close_node])
    store.papers.append(
        Paper(id=close_node.paper_id, source_ref="close-ref", extracted_metadata={"title": "Close"})
    )
    _seed_papers_for_nodes(store)
    session = _FakeSession(store)

    response = await _post(
        f"/api/teams/{_TEAM_ID}/knowledge/search",
        session,
        {"query": "a"},
    )

    assert response.status_code == 200
    results = response.json()
    assert len(results) == 3
    # The axis-0 node (aligned with the query embedding) ranks first; the
    # orthogonal and zero-magnitude nodes both score 0.
    assert results[0]["node_id"] == str(close_node.id)
    assert results[0]["score"] > 0.0
    assert results[0]["source_ref"] == "close-ref"
    assert results[0]["title"] == "Close"
    assert {r["title"] for r in results[1:]} == {None}
    scores_by_id = {result["node_id"]: result["score"] for result in results}
    assert scores_by_id[str(far_node.id)] == pytest.approx(0.0)
    assert scores_by_id[str(zero_node.id)] == pytest.approx(0.0)
    # The query was embedded through the seam.
    assert embedding_service.texts == ["a"]


@pytest.mark.anyio
async def test_search_respects_limit(
    seams: tuple[FakeEmbeddingService, FakeEdgeBuilder],
) -> None:
    embedding_service, _ = seams
    store = _store_with_team_kb()
    for index in range(3):
        store.kb_nodes.append(
            KB_Node(
                knowledge_base_id=_KB_ID,
                paper_id=uuid4(),
                embedding=await embedding_service.embed(f"paper-{index}"),
            )
        )
    _seed_papers_for_nodes(store)
    session = _FakeSession(store)

    response = await _post(
        f"/api/teams/{_TEAM_ID}/knowledge/search",
        session,
        {"query": "paper-0", "limit": 2},
    )

    assert response.status_code == 200
    assert len(response.json()) == 2


@pytest.mark.anyio
async def test_search_missing_team_kb_returns_500(
    seams: tuple[FakeEmbeddingService, FakeEdgeBuilder],
) -> None:
    store = _Store()
    session = _FakeSession(store)

    response = await _post(
        f"/api/teams/{_TEAM_ID}/knowledge/search",
        session,
        {"query": "anything"},
    )

    assert response.status_code == 500
    assert response.json()["detail"] == "Team knowledge base not found"


class _NoMembershipSession:
    """A fake async session whose membership lookup resolves no Membership.

    Lets the real :func:`app.deps.require_team_member` guard run end-to-end so
    the ``403`` non-member path is exercised on both KB routes.
    """

    class _Result:
        class _Scalars:
            def first(self) -> None:
                return None

        def scalars(self) -> _NoMembershipSession._Result._Scalars:
            return self._Scalars()

    async def execute(self, statement: Any) -> _NoMembershipSession._Result:
        return self._Result()


class _SimpleUser:
    """Minimal stand-in for the acting User passed to the team guard."""

    id: UUID = _USER_ID


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("path", "body"),
    [
        ("papers", {"source_ref": "arxiv:1234.5678"}),
        ("search", {"query": "anything"}),
        ("graph", None),
    ],
)
async def test_non_member_is_forbidden(
    seams: tuple[FakeEmbeddingService, FakeEdgeBuilder], path: str, body: dict[str, str] | None
) -> None:
    async def _current_user() -> _SimpleUser:
        return _SimpleUser()

    session = _NoMembershipSession()
    app.dependency_overrides[get_session] = _override_session(session)  # type: ignore[arg-type]
    app.dependency_overrides[deps.get_current_user] = _current_user
    try:
        transport = httpx2.ASGITransport(app=app)
        async with httpx2.AsyncClient(transport=transport, base_url="http://test") as client:
            if body is None:
                response = await client.get(f"/api/teams/{_TEAM_ID}/knowledge")
            else:
                response = await client.post(f"/api/teams/{_TEAM_ID}/knowledge/{path}", json=body)
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 403
    assert response.json()["detail"] == "Not a member of this team"


def test_cosine_similarity_raises_on_unequal_length_vectors() -> None:
    # The module-local helper matches app.embeddings._cosine_similarity: vectors
    # of different widths raise ValueError (via zip(..., strict=True)) rather than
    # being silently mis-scored over a shared prefix, so the two implementations
    # agree and a width mismatch fails loudly.
    with pytest.raises(ValueError):
        _cosine_similarity([1.0, 0.0, 0.0], [1.0, 0.0])


@pytest.mark.anyio
async def test_submission_auto_add_then_search_surfaces_the_paper(
    seams: tuple[FakeEmbeddingService, FakeEdgeBuilder],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Close the submission -> search loop over the shared in-memory store: submit
    # a Project (which auto-adds its Paper to the Team's KB as a KB_Node), then
    # search the same Team's KB and assert that Paper's node appears in the ranked
    # results. DB-free throughout: the KB_Node is only ever staged into the fake
    # store, never persisted to a live DB (CI Postgres has no pgvector).
    monkeypatch.setattr(projects, "launch_pipeline", lambda project_id, started_by_user_id: None)
    store = _store_with_team_kb()

    # Submit the Project: the submission auto-add stages the Paper's KB_Node into
    # the shared store through the SAME registered FakeEmbeddingService the search
    # below reuses, so the query and the stored node embedding are comparable.
    submit_response = await _post(
        f"/api/teams/{_TEAM_ID}/projects",
        _FakeSession(store),
        {"name": "KB Project", "source_ref": "arxiv:1234.5678"},
    )
    assert submit_response.status_code == 201
    # The auto-add committed exactly one KB_Node for the submitted Paper under the
    # Team's KB.
    assert len(store.kb_nodes) == 1
    submitted_node = store.kb_nodes[0]
    assert submitted_node.knowledge_base_id == _KB_ID

    # Search the same Team's KB; the submitted Paper's node must appear in the
    # ranked results. (The fake embedding is constant across equal text, so we
    # assert presence of the node rather than a specific rank.)
    search_response = await _post(
        f"/api/teams/{_TEAM_ID}/knowledge/search",
        _FakeSession(store),
        {"query": "arxiv:1234.5678"},
    )
    assert search_response.status_code == 200
    results = search_response.json()
    result_node_ids = {result["node_id"] for result in results}
    assert str(submitted_node.id) in result_node_ids


def _node(paper: Paper, kb_id: UUID = _KB_ID) -> KB_Node:
    return KB_Node(knowledge_base_id=kb_id, paper_id=paper.id, embedding=[1.0])


def _project(paper: Paper, team_id: UUID, visibility: str, seconds: int = 0) -> Project:
    project = Project(
        team_id=team_id,
        paper_id=paper.id,
        created_by_user_id=_USER_ID,
        name="p",
        visibility=visibility,  # type: ignore[arg-type]
    )
    project.created_at = project.created_at.replace(second=seconds)
    return project


@pytest.mark.anyio
async def test_graph_empty_team_returns_empty_lists() -> None:
    response = await _get(f"/api/teams/{_TEAM_ID}/knowledge", _FakeSession(_store_with_team_kb()))

    assert response.status_code == 200
    assert response.json() == {"nodes": [], "edges": []}


@pytest.mark.anyio
async def test_graph_missing_team_kb_returns_500() -> None:
    response = await _get(f"/api/teams/{_TEAM_ID}/knowledge", _FakeSession(_Store()))

    assert response.status_code == 500


@pytest.mark.anyio
async def test_graph_nodes_titles_ordering_and_edges() -> None:
    store = _store_with_team_kb()
    store.knowledge_bases.append(Knowledge_Base(id=_OTHER_KB_ID, team_id=_OTHER_TEAM_ID))
    zebra = Paper(source_ref="z-ref", extracted_metadata={"title": "zebra"})
    alpha = Paper(source_ref="a-ref", extracted_metadata={"title": "Alpha"})
    empty = Paper(source_ref="b-ref", extracted_metadata={"title": ""})
    non_string = Paper(source_ref="Cc-ref", extracted_metadata={"title": 7})
    absent = Paper(source_ref="d-ref")
    papers = [zebra, alpha, empty, non_string, absent]
    store.papers.extend(papers)
    nodes = [_node(paper) for paper in papers]
    store.kb_nodes.extend(nodes)
    # A node with no Paper row is skipped defensively.
    store.kb_nodes.append(KB_Node(knowledge_base_id=_KB_ID, paper_id=uuid4(), embedding=[1.0]))
    foreign = _node(alpha, _OTHER_KB_ID)
    store.kb_nodes.append(foreign)
    own_edge = KB_Edge(
        knowledge_base_id=_KB_ID,
        src_node_id=nodes[0].id,
        dst_node_id=nodes[1].id,
        relationship="semantic",
        weight=0.5,
    )
    keyword_edge = KB_Edge(
        knowledge_base_id=_KB_ID,
        src_node_id=nodes[1].id,
        dst_node_id=nodes[2].id,
        relationship="keyword",
    )
    foreign_edge = KB_Edge(
        knowledge_base_id=_OTHER_KB_ID,
        src_node_id=foreign.id,
        dst_node_id=foreign.id,
        relationship="author",
    )
    store.kb_edges.extend([own_edge, keyword_edge, foreign_edge])

    response = await _get(f"/api/teams/{_TEAM_ID}/knowledge", _FakeSession(store))

    assert response.status_code == 200
    body = response.json()
    assert [(n["title"], n["source_ref"]) for n in body["nodes"]] == [
        ("Alpha", "a-ref"),
        (None, "b-ref"),
        (None, "Cc-ref"),
        (None, "d-ref"),
        ("zebra", "z-ref"),
    ]
    assert {n["project_id"] for n in body["nodes"]} == {None}
    assert body["nodes"][0]["node_id"] == str(nodes[1].id)
    assert body["nodes"][0]["paper_id"] == str(alpha.id)
    assert {e["id"] for e in body["edges"]} == {str(own_edge.id), str(keyword_edge.id)}
    by_id = {e["id"]: e for e in body["edges"]}
    assert by_id[str(own_edge.id)] == {
        "id": str(own_edge.id),
        "source": str(nodes[0].id),
        "target": str(nodes[1].id),
        "relationship": "semantic",
        "weight": 0.5,
    }
    assert by_id[str(keyword_edge.id)]["weight"] is None


@pytest.mark.anyio
async def test_graph_project_id_prefers_own_team_then_public_other_team() -> None:
    store = _store_with_team_kb()
    own = Paper(source_ref="own")
    both = Paper(source_ref="both")
    public_other = Paper(source_ref="public")
    private_other = Paper(source_ref="private")
    store.papers.extend([own, both, public_other, private_other])
    store.kb_nodes.extend(_node(p) for p in (own, both, public_other, private_other))
    own_project = _project(own, _TEAM_ID, "private")
    own_both = _project(both, _TEAM_ID, "private", seconds=2)
    other_both = _project(both, _OTHER_TEAM_ID, "public", seconds=1)
    other_public = _project(public_other, _OTHER_TEAM_ID, "public")
    other_private = _project(private_other, _OTHER_TEAM_ID, "private")
    store.projects.extend([other_both, own_both, own_project, other_public, other_private])

    response = await _get(f"/api/teams/{_TEAM_ID}/knowledge", _FakeSession(store))

    by_ref = {n["source_ref"]: n["project_id"] for n in response.json()["nodes"]}
    assert by_ref == {
        "own": str(own_project.id),
        "both": str(own_both.id),
        "public": str(other_public.id),
        "private": None,
    }


@pytest.mark.anyio
async def test_search_skips_node_without_paper(
    seams: tuple[FakeEmbeddingService, FakeEdgeBuilder],
) -> None:
    store = _store_with_team_kb()
    store.kb_nodes.append(KB_Node(knowledge_base_id=_KB_ID, paper_id=uuid4(), embedding=[1.0] * 8))

    response = await _post(
        f"/api/teams/{_TEAM_ID}/knowledge/search", _FakeSession(store), {"query": "a"}
    )

    assert response.status_code == 200
    assert response.json() == []


@pytest.mark.anyio
async def test_add_via_source_ref_reuses_existing_node_for_same_normalized_ref(
    seams: tuple[FakeEmbeddingService, FakeEdgeBuilder],
) -> None:
    store = _store_with_team_kb()
    paper = Paper(source_ref="arXiv:1607.01759")
    store.papers.append(paper)
    node = KB_Node(knowledge_base_id=_KB_ID, paper_id=paper.id, embedding=[1.0])
    store.kb_nodes.append(node)
    session = _FakeSession(store)

    response = await _post(
        f"/api/teams/{_TEAM_ID}/knowledge/papers",
        session,
        {"source_ref": "  ARXIV:1607.01759 "},
    )

    assert response.status_code == 201
    body = response.json()
    assert body["node_id"] == str(node.id)
    assert body["paper_id"] == str(paper.id)
    assert body["edge_count"] == 0
    assert store.kb_nodes == [node]
    assert store.papers == [paper]


@pytest.mark.anyio
async def test_add_via_public_project_reuses_node_for_equal_source_ref_other_paper(
    seams: tuple[FakeEmbeddingService, FakeEdgeBuilder],
) -> None:
    store = _store_with_team_kb()
    mine = Paper(source_ref="arxiv:1111.2222")
    theirs = Paper(source_ref="ARXIV:1111.2222")
    store.papers.extend([mine, theirs])
    node = KB_Node(knowledge_base_id=_KB_ID, paper_id=mine.id, embedding=[1.0])
    store.kb_nodes.append(node)
    project = Project(
        name="p",
        team_id=_OTHER_TEAM_ID,
        paper_id=theirs.id,
        created_by_user_id=uuid4(),
        visibility="public",
    )
    store.projects.append(project)

    response = await _post(
        f"/api/teams/{_TEAM_ID}/knowledge/papers",
        _FakeSession(store),
        {"public_project_id": str(project.id)},
    )

    assert response.status_code == 201
    assert response.json()["node_id"] == str(node.id)
    assert store.kb_nodes == [node]


@pytest.mark.anyio
async def test_add_ignores_node_without_paper_when_deduping(
    seams: tuple[FakeEmbeddingService, FakeEdgeBuilder],
) -> None:
    store = _store_with_team_kb()
    store.kb_nodes.append(KB_Node(knowledge_base_id=_KB_ID, paper_id=uuid4(), embedding=[1.0]))

    response = await _post(
        f"/api/teams/{_TEAM_ID}/knowledge/papers",
        _FakeSession(store),
        {"source_ref": "arxiv:9999.0000"},
    )

    assert response.status_code == 201
    assert len(store.kb_nodes) == 2


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("title", "expected"),
    [("  Bag of Tricks  ", {"title": "Bag of Tricks"}), ("   ", {}), (None, {})],
)
async def test_add_via_source_ref_stores_trimmed_title(
    seams: tuple[FakeEmbeddingService, FakeEdgeBuilder], title: str | None, expected: dict[str, str]
) -> None:
    store = _store_with_team_kb()
    body: dict[str, str] = {"source_ref": "arxiv:1"}
    if title is not None:
        body["title"] = title

    response = await _post(f"/api/teams/{_TEAM_ID}/knowledge/papers", _FakeSession(store), body)

    assert response.status_code == 201
    assert store.papers[0].extracted_metadata == expected


@pytest.mark.anyio
@pytest.mark.parametrize(
    "body",
    [
        {"source_ref": "arxiv:1", "title": "x" * 501},
        {"public_project_id": str(uuid4()), "title": "Has its own"},
    ],
)
async def test_add_rejects_invalid_title(
    seams: tuple[FakeEmbeddingService, FakeEdgeBuilder], body: dict[str, str]
) -> None:
    store = _store_with_team_kb()

    response = await _post(f"/api/teams/{_TEAM_ID}/knowledge/papers", _FakeSession(store), body)

    assert response.status_code == 422
    assert store.kb_nodes == []


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("metadata", "expected"),
    [({}, "New"), ({"title": ""}, "New"), ({"title": "Old", "k": 1}, "Old")],
)
async def test_dedupe_fills_missing_title_but_keeps_existing(
    seams: tuple[FakeEmbeddingService, FakeEdgeBuilder],
    metadata: dict[str, object],
    expected: str,
) -> None:
    store = _store_with_team_kb()
    paper = Paper(source_ref="arxiv:7", extracted_metadata=metadata)
    store.papers.append(paper)
    store.kb_nodes.append(_node(paper))

    response = await _post(
        f"/api/teams/{_TEAM_ID}/knowledge/papers",
        _FakeSession(store),
        {"source_ref": " ARXIV:7 ", "title": "New"},
    )

    assert response.status_code == 201
    assert len(store.kb_nodes) == 1
    assert paper.extracted_metadata["title"] == expected
    assert paper.extracted_metadata.get("k") == metadata.get("k")
