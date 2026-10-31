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
from pydantic import BaseModel, Field, model_validator
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.db import get_session
from app.deps import require_team_member
from app.knowledge import add_paper_to_kb, get_team_knowledge_base
from app.models import KB_Node, Membership, Paper, Project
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
    """

    source_ref: Annotated[str, Field(min_length=1, max_length=2048)] | None = None
    public_project_id: UUID | None = None

    @model_validator(mode="after")
    def _require_exactly_one(self) -> KnowledgePaperAddRequest:
        """Reject a request that does not supply exactly one of the two references."""
        provided = [self.source_ref is not None, self.public_project_id is not None]
        if sum(provided) != 1:
            raise ValueError("exactly one of source_ref or public_project_id is required")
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
    """One ranked search hit: a KB_Node and its relevance score (Req 14.7)."""

    node_id: UUID
    paper_id: UUID
    score: float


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
    and added (Req 14.2).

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
        paper = Paper(source_ref=payload.source_ref)

    try:
        if payload.public_project_id is None:
            session.add(paper)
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
        paper_id=paper.id,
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
    scored = [
        KnowledgeSearchResultResponse(
            node_id=node.id,
            paper_id=node.paper_id,
            score=_cosine_similarity(query_embedding, node.embedding),
        )
        for node in nodes
    ]
    scored.sort(key=lambda result: (-result.score, result.node_id.bytes))
    return scored[: payload.limit]
