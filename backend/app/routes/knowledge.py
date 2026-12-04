"""Knowledge Base routes: add a Paper and semantically search the KB.

Both endpoints are team-scoped under ``/api/teams/{team_id}/knowledge/...`` and
member-guarded by :func:`~app.deps.require_team_member`, so a non-member is
rejected with ``403`` before any work runs (Req 14.6, 14.7).

``POST /api/teams/{team_id}/knowledge/papers`` adds a Paper to the acting Team's
Knowledge Base (Req 14.2, 14.3). The request body is a one-of: either a raw
``source_ref`` (a brand-new Paper is created and added) or a ``public_project_id``
(the referenced Project's *existing* Paper is added, provided the Project is
``public``). Because the home feed ranks a Project by the count of DISTINCT
Knowledge_Base ``team_id`` holding a KB_Node for its Paper, simply inserting the
KB_Node under the acting Team's KB is what makes the public Project's
``kb_add_count`` reflect the new distinct Team — there is no counter column to
bump (see :mod:`app.routes.feed`). On every add, the node embedding is computed
through the :class:`~app.embeddings.EmbeddingService` seam and the KB_Edges to
the KB's existing nodes through the :class:`~app.embeddings.EdgeBuilder` seam,
both reached only via :mod:`app.pipeline.providers` (Req 8.3, 14.4, 14.5). The
node and its edges are staged and committed in one transaction; a failure rolls
back and surfaces a ``500``.

``POST /api/teams/{team_id}/knowledge/search`` embeds the query text through the
EmbeddingService seam and returns the Team's KB_Nodes ranked by semantic
relevance (Req 14.7). Ranking is computed in Python over the stored node
embeddings (cosine similarity) rather than via pgvector ordering, so the handler
is deterministic under the fake seam and needs no pgvector — the CI Postgres has
no pgvector extension, so a live-DB similarity ordering could not run there.

The acting Team's Knowledge_Base is resolved by lookup on the unique
``team_id`` through :func:`app.knowledge.get_team_knowledge_base`: every
API-created Team already owns exactly one KB (created in the ``POST /api/teams``
transaction, :mod:`app.routes.teams`), so these routes never create a KB. This
lookup-only design intentionally supersedes the obsolete get-or-create team-KB
workaround from the stale ``FEAT-011`` plan; a theoretical team-with-no-KB is a
defensive ``500``.
"""

from __future__ import annotations

import math
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field, StringConstraints, field_validator, model_validator
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.db import get_session
from app.deps import require_team_member
from app.knowledge import (
    add_paper_to_kb,
    find_kb_node_for_source_ref,
    get_team_knowledge_base,
)
from app.models import KB_Edge, KB_Node, Membership, Paper, Project, Relationship
from app.pipeline.providers import get_embedding_service

router = APIRouter(tags=["knowledge"])

_DEFAULT_SEARCH_LIMIT = 20
"""The default number of ranked nodes the search route returns."""


def _cosine_similarity(left: list[float], right: list[float]) -> float:
    """Return the cosine similarity of two equal-length vectors.

    A module-local copy of the similarity used by :mod:`app.embeddings` (the
    private symbol there is intentionally not imported, so the search ranking
    keeps its own copy): the search ranking is computed in Python over the node
    embeddings. Vectors of unequal length ``raise ValueError`` here — matching
    :func:`app.embeddings._cosine_similarity`, which pairs the elements with
    ``zip(..., strict=True)`` — so a width mismatch fails loudly instead of being
    silently mis-scored over a shared prefix, and the two implementations agree.
    The zero-magnitude guard returns ``0.0`` so an all-zero embedding never
    spuriously matches.
    """
    dot = sum(a * b for a, b in zip(left, right, strict=True))
    left_norm = math.sqrt(sum(value * value for value in left))
    right_norm = math.sqrt(sum(value * value for value in right))
    if left_norm == 0.0 or right_norm == 0.0:
        return 0.0
    return dot / (left_norm * right_norm)


class KnowledgePaperAddRequest(BaseModel):
    """Body of a KB paper-add request: exactly one of two references.

    ``source_ref`` adds a brand-new Paper created from the reference (Req 14.2);
    ``public_project_id`` adds the referenced public Project's *existing* Paper
    (Req 14.3). Exactly one must be supplied: a request omitting both, or
    supplying both, is rejected with ``422`` before the handler runs.

    ``title`` optionally names a manually added Paper. It is trimmed (blank
    becomes ``None``), capped at 500 characters and only allowed together with
    ``source_ref``: a public Project's Paper already has its own metadata.
    """

    source_ref: Annotated[str, Field(min_length=1, max_length=2048)] | None = None
    public_project_id: UUID | None = None
    title: Annotated[str, StringConstraints(strip_whitespace=True, max_length=500)] | None = None

    @field_validator("title")
    @classmethod
    def _blank_title_is_none(cls, value: str | None) -> str | None:
        """Treat a blank title as not supplied."""
        return value or None

    @model_validator(mode="after")
    def _require_exactly_one(self) -> KnowledgePaperAddRequest:
        """Reject a request that does not supply exactly one of the two references."""
        provided = [self.source_ref is not None, self.public_project_id is not None]
        if sum(provided) != 1:
            raise ValueError("exactly one of source_ref or public_project_id is required")
        if self.title is not None and self.source_ref is None:
            raise ValueError("title is only allowed together with source_ref")
        return self


class KnowledgePaperAddResponse(BaseModel):
    """Payload returned when a Paper is added to the Team's KB (Req 14.2–14.5).

    Carries the new ``node_id``, the added ``paper_id`` and the owning
    ``knowledge_base_id``, and ``edge_count`` — the number of KB_Edges the
    edge-builder seam produced for the add. ``repo_url`` is the referenced public
    Project's acquired repository URL on the ``public_project_id`` path (Req
    14.3), ``None`` on the raw ``source_ref`` path.
    """

    node_id: UUID
    paper_id: UUID
    knowledge_base_id: UUID
    edge_count: int
    repo_url: str | None


class KnowledgeSearchRequest(BaseModel):
    """Body of a KB semantic-search request (Req 14.7).

    ``query`` is the non-empty search text embedded through the EmbeddingService
    seam and compared against the Team's node embeddings. ``limit`` caps the
    number of ranked results returned.
    """

    query: Annotated[str, Field(min_length=1)]
    limit: Annotated[int, Field(gt=0)] = _DEFAULT_SEARCH_LIMIT


class KnowledgeSearchResultResponse(BaseModel):
    """One ranked search hit: a KB_Node, its Paper's name and its relevance score.

    ``source_ref`` and ``title`` come from the node's Paper (``title`` per
    :func:`_paper_title`).
    """

    node_id: UUID
    paper_id: UUID
    source_ref: str
    title: str | None
    score: float


class KnowledgeNodeResponse(BaseModel):
    """One graph node: a KB_Node, its Paper's name and a linked Project, if any."""

    node_id: UUID
    paper_id: UUID
    source_ref: str
    title: str | None
    project_id: UUID | None


class KnowledgeEdgeResponse(BaseModel):
    """One graph edge between two KB_Nodes of the same Knowledge_Base."""

    id: UUID
    source: UUID
    target: UUID
    relationship: Relationship
    weight: float | None


class KnowledgeGraphResponse(BaseModel):
    """A Team's Knowledge Base as a graph of nodes and edges."""

    nodes: list[KnowledgeNodeResponse]
    edges: list[KnowledgeEdgeResponse]


def _paper_title(paper: Paper) -> str | None:
    """Return ``extracted_metadata["title"]`` when it is a non-empty string, else ``None``."""
    title = paper.extracted_metadata.get("title")
    return title if isinstance(title, str) and title else None


async def _load_paper(session: AsyncSession, paper_id: UUID) -> Paper | None:
    """Return the Paper with ``paper_id`` (one equality query per id), or ``None``."""
    result = await session.execute(select(Paper).where(Paper.id == paper_id))
    return result.scalars().first()


async def _linked_project_id(session: AsyncSession, paper_id: UUID, team_id: UUID) -> UUID | None:
    """Return the Project id to link a Paper to for ``team_id``'s graph.

    A Project owned by the Team wins; otherwise a public Project of another Team;
    otherwise ``None``.
    """
    result = await session.execute(select(Project).where(Project.paper_id == paper_id))
    projects = sorted(result.scalars().all(), key=lambda project: (project.created_at, project.id))
    for project in projects:
        if project.team_id == team_id:
            return project.id
    for project in projects:
        if project.visibility == "public":
            return project.id
    return None


@router.post("/teams/{team_id}/knowledge/papers", status_code=status.HTTP_201_CREATED)
async def add_knowledge_paper(
    team_id: UUID,
    payload: KnowledgePaperAddRequest,
    _membership: Annotated[Membership, Depends(require_team_member)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> KnowledgePaperAddResponse:
    """Add a Paper to the acting Team's Knowledge Base as a KB_Node with edges.

    Member-guarded (:func:`~app.deps.require_team_member`), so a non-member is
    rejected with ``403`` before any work runs (Req 14.6). The request supplies
    exactly one of ``source_ref`` or ``public_project_id`` (else ``422``). For
    ``public_project_id`` the referenced Project is loaded (``404`` if unknown)
    and required to be ``public`` (``403`` otherwise, Req 14.4); that Project's
    *existing* Paper is added — no new Paper is created — so inserting the KB_Node
    under the acting Team's KB makes the public Project's ``kb_add_count`` reflect
    the new distinct Team (Req 14.3). For ``source_ref`` a new Paper is created
    and added (Req 14.2). A Paper whose normalized ``source_ref`` already has a
    node in the KB is not added again: the existing node is returned (``201``,
    ``edge_count`` ``0``) and no Paper row is created; a supplied ``title`` only
    fills that Paper's missing title and never overwrites an existing one.

    The Team's Knowledge_Base is resolved by lookup on the unique ``team_id``
    (never created here). The node embedding and its edges are computed through
    the provider seams and staged, then committed in one transaction; a failure
    rolls back and surfaces ``500`` so no partial node/edges remain.

    Raises:
        HTTPException: ``404`` for an unknown ``public_project_id``, ``403`` when
            that Project is not public, ``500`` when the Team has no KB or the
            persistence fails.
    """
    knowledge_base = await get_team_knowledge_base(session, team_id)

    paper: Paper
    repo_url: str | None = None
    if payload.public_project_id is not None:
        project_result = await session.execute(
            select(Project).where(Project.id == payload.public_project_id)
        )
        project = project_result.scalars().first()
        if project is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Project not found",
            )
        if project.visibility != "public":
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Project is not public",
            )
        paper_result = await session.execute(select(Paper).where(Paper.id == project.paper_id))
        existing_paper = paper_result.scalars().first()
        if existing_paper is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Project paper not found",
            )
        paper = existing_paper
        repo_url = project.repo_url
    else:
        assert payload.source_ref is not None  # noqa: S101 - guaranteed by request validation
        paper = Paper(
            source_ref=payload.source_ref,
            extracted_metadata={} if payload.title is None else {"title": payload.title},
        )

    try:
        existing_node = await find_kb_node_for_source_ref(session, knowledge_base, paper.source_ref)
        if existing_node is None and payload.public_project_id is None:
            session.add(paper)
        elif existing_node is not None and payload.title is not None:
            existing_paper = await _load_paper(session, existing_node.paper_id)
            if existing_paper is not None and _paper_title(existing_paper) is None:
                existing_paper.extracted_metadata = {
                    **existing_paper.extracted_metadata,
                    "title": payload.title,
                }
        node, edge_count = await add_paper_to_kb(session, knowledge_base, paper)
        await session.commit()
    except Exception as exc:
        await session.rollback()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to add the paper to the knowledge base",
        ) from exc

    return KnowledgePaperAddResponse(
        node_id=node.id,
        paper_id=node.paper_id,
        knowledge_base_id=knowledge_base.id,
        edge_count=edge_count,
        repo_url=repo_url,
    )


@router.post("/teams/{team_id}/knowledge/search", status_code=status.HTTP_200_OK)
async def search_knowledge(
    team_id: UUID,
    payload: KnowledgeSearchRequest,
    _membership: Annotated[Membership, Depends(require_team_member)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> list[KnowledgeSearchResultResponse]:
    """Return the Team's KB_Nodes ranked by semantic relevance to the query.

    Member-guarded, so a non-member is rejected with ``403`` before any work runs
    (Req 14.6, 14.7). The Team's Knowledge_Base is resolved by lookup on the
    unique ``team_id`` (a missing KB is a defensive ``500``). The query is
    embedded through the EmbeddingService seam and every KB_Node's stored
    embedding is scored against it by cosine similarity in Python — not via
    pgvector — so the ordering is deterministic under the fake seam and needs no
    pgvector extension. Results are sorted by score descending with the node id
    as a stable tiebreaker and capped at ``limit`` (Req 14.7).

    Raises:
        HTTPException: ``500`` when the Team has no Knowledge_Base.
    """
    knowledge_base = await get_team_knowledge_base(session, team_id)
    query_embedding = await get_embedding_service().embed(payload.query)
    nodes_result = await session.execute(
        select(KB_Node).where(KB_Node.knowledge_base_id == knowledge_base.id)
    )
    nodes = list(nodes_result.scalars().all())
    scored: list[KnowledgeSearchResultResponse] = []
    for node in nodes:
        paper = await _load_paper(session, node.paper_id)
        if paper is None:  # unreachable under the paper_id FK
            continue
        scored.append(
            KnowledgeSearchResultResponse(
                node_id=node.id,
                paper_id=node.paper_id,
                source_ref=paper.source_ref,
                title=_paper_title(paper),
                score=_cosine_similarity(query_embedding, node.embedding),
            )
        )
    scored.sort(key=lambda result: (-result.score, result.node_id.bytes))
    return scored[: payload.limit]


@router.get("/teams/{team_id}/knowledge", status_code=status.HTTP_200_OK)
async def get_knowledge_graph(
    team_id: UUID,
    _membership: Annotated[Membership, Depends(require_team_member)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> KnowledgeGraphResponse:
    """Return the Team's Knowledge Base as nodes and edges.

    Member-guarded (``403`` for a non-member). Nodes are ordered by title (or
    ``source_ref``) case-insensitively; only edges of this Team's Knowledge_Base
    are returned. A node's ``project_id`` is the Team's own Project for the Paper,
    else a public Project of another Team, else ``None``.

    Raises:
        HTTPException: ``500`` when the Team has no Knowledge_Base.
    """
    knowledge_base = await get_team_knowledge_base(session, team_id)
    nodes_result = await session.execute(
        select(KB_Node).where(KB_Node.knowledge_base_id == knowledge_base.id)
    )
    nodes: list[KnowledgeNodeResponse] = []
    for node in nodes_result.scalars().all():
        paper = await _load_paper(session, node.paper_id)
        if paper is None:  # unreachable under the paper_id FK
            continue
        nodes.append(
            KnowledgeNodeResponse(
                node_id=node.id,
                paper_id=node.paper_id,
                source_ref=paper.source_ref,
                title=_paper_title(paper),
                project_id=await _linked_project_id(session, node.paper_id, team_id),
            )
        )
    nodes.sort(key=lambda item: ((item.title or item.source_ref).casefold(), item.node_id.bytes))
    edges_result = await session.execute(
        select(KB_Edge).where(KB_Edge.knowledge_base_id == knowledge_base.id)
    )
    edges = [
        KnowledgeEdgeResponse(
            id=edge.id,
            source=edge.src_node_id,
            target=edge.dst_node_id,
            relationship=edge.relationship,
            weight=edge.weight,
        )
        for edge in edges_result.scalars().all()
    ]
    return KnowledgeGraphResponse(nodes=nodes, edges=edges)
