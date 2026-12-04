"""Knowledge Base staging helpers shared by the KB and submission routes.

Adding a Paper to a Team's Knowledge Base is the same transaction-staging work
whether it is driven explicitly through ``POST /api/teams/{team_id}/knowledge/papers``
(:mod:`app.routes.knowledge`) or implicitly when a Project is submitted
(:func:`app.routes.projects.submit_project` auto-adds the Project's Paper). To
keep a single implementation of that logic — and to avoid duplicating it across
two route modules — both helpers live here (Req 14.1, 14.2, 14.3, 14.5).

Two deliberate design choices are encoded here:

* **Lookup, never create.** Every API-created Team already owns exactly one
  :class:`~app.models.Knowledge_Base`, created in the single ``POST /api/teams``
  transaction (:mod:`app.routes.teams`), and ``Knowledge_Base.team_id`` is
  unique. So :func:`get_team_knowledge_base` only ever *looks up* the team's KB
  by ``team_id``; it never creates one. The theoretical "team with no KB" case
  cannot arise for an API-created Team, so it is surfaced as a defensive ``500``
  rather than papered over by creating a KB on the fly. This lookup-only
  approach intentionally supersedes the obsolete get-or-create team-KB workaround
  prescribed by the stale ``FEAT-011`` plan.
* **Stage only, never commit.** :func:`add_paper_to_kb` only ``add``\\ s the new
  :class:`~app.models.KB_Node` and its :class:`~app.models.KB_Edge`\\ s to the
  session; the caller owns the ``commit`` / ``rollback``. This lets the KB add
  participate in the caller's transaction, so a KB-add failure rolls back the
  whole operation (the Project submission's atomic 500/rollback contract stays
  intact, Req 1.6).

Both the :class:`~app.embeddings.EmbeddingService` and
:class:`~app.embeddings.EdgeBuilder` seams are reached *only* through the
:mod:`app.pipeline.providers` getters, so a test substitutes a deterministic
fake for each without the helpers knowing (Req 8.3, 14.5).
"""

from __future__ import annotations

from uuid import UUID

from fastapi import HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.models import KB_Node, Knowledge_Base, Paper
from app.pipeline.providers import get_edge_builder, get_embedding_service


async def get_team_knowledge_base(session: AsyncSession, team_id: UUID) -> Knowledge_Base:
    """Return the single :class:`~app.models.Knowledge_Base` owned by ``team_id``.

    Looks the KB up by the unique ``team_id`` (the ``POST /api/teams`` transaction
    is the single source of truth for a Team having a KB, so this helper never
    creates one). A missing KB cannot happen for an API-created Team, so it is a
    defensive condition surfaced as ``500``.

    Raises:
        HTTPException: ``500`` when the Team has no Knowledge_Base (a defensive
            branch that never fires for an API-created Team).
    """
    result = await session.execute(select(Knowledge_Base).where(Knowledge_Base.team_id == team_id))
    knowledge_base = result.scalars().first()
    if knowledge_base is None:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Team knowledge base not found",
        )
    return knowledge_base


def normalize_source_ref(source_ref: str) -> str:
    """Return the dedupe key for a Paper's ``source_ref`` (stripped and casefolded)."""
    return source_ref.strip().casefold()


async def find_kb_node_for_source_ref(
    session: AsyncSession, knowledge_base: Knowledge_Base, source_ref: str
) -> KB_Node | None:
    """Return the KB's existing node whose Paper has the same normalized ``source_ref``.

    A Knowledge_Base holds one node per paper: submitting the same paper again
    reuses its node instead of adding a duplicate. When legacy duplicates exist
    the earliest node (by id) is returned so the choice is deterministic.
    """
    key = normalize_source_ref(source_ref)
    result = await session.execute(
        select(KB_Node).where(KB_Node.knowledge_base_id == knowledge_base.id)
    )
    matches: list[KB_Node] = []
    for node in result.scalars().all():
        paper_result = await session.execute(select(Paper).where(Paper.id == node.paper_id))
        node_paper = paper_result.scalars().first()
        if node_paper is not None and normalize_source_ref(node_paper.source_ref) == key:
            matches.append(node)
    return min(matches, key=lambda node: node.id.bytes) if matches else None


async def add_paper_to_kb(
    session: AsyncSession, knowledge_base: Knowledge_Base, paper: Paper
) -> tuple[KB_Node, int]:
    """Stage a :class:`~app.models.KB_Node` for ``paper`` and its edges in the KB.

    Computes the node embedding via the :class:`~app.embeddings.EmbeddingService`
    seam over the Paper's ``source_ref`` (a :class:`~app.models.KB_Node` carries
    no richer text), builds the node, derives its edges to the KB's existing
    nodes via the :class:`~app.embeddings.EdgeBuilder` seam, and ``add``\\ s the
    node and every edge to the session (Req 14.2, 14.3, 14.5). Only staging is
    done here; the caller owns the ``commit`` so the KB add joins the caller's
    transaction. Returns the new node and the number of edges staged.

    If the KB already holds a node for a Paper with the same normalized
    ``source_ref`` (see :func:`normalize_source_ref`), nothing is staged and that
    existing node is returned with ``0`` edges.
    """
    existing_node = await find_kb_node_for_source_ref(session, knowledge_base, paper.source_ref)
    if existing_node is not None:
        return existing_node, 0
    embedding = await get_embedding_service().embed(paper.source_ref)
    node = KB_Node(
        knowledge_base_id=knowledge_base.id,
        paper_id=paper.id,
        embedding=embedding,
    )
    existing_result = await session.execute(
        select(KB_Node).where(KB_Node.knowledge_base_id == knowledge_base.id)
    )
    existing_nodes = list(existing_result.scalars().all())
    edges = await get_edge_builder().candidate_edges(node, existing_nodes)
    session.add(node)
    for edge in edges:
        session.add(edge)
    return node, len(edges)
