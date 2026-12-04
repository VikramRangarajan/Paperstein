"""Global home-feed route.

``GET /api/feed`` serves the Home_Feed: a global, unowned view of every
:class:`~app.models.Project` with Visibility ``public`` across all Teams
(Req 20.1, 20.4). It is a discovery surface, so it is not team-scoped — it
returns all public Projects, never scoped to the acting User's Teams. The acting
User is still resolved via :func:`~app.deps.get_current_user` (public reads
resolve a User but require no Membership, per the design's auth model), so a
request without a valid ``X-Auth-Reference`` is rejected before the feed is read.

The Projects are ranked by ``kb_add_count`` — the number of distinct Teams that
have added the Project's Paper to their Knowledge_Base — descending, with
``created_at`` descending as the tiebreaker (Req 20.2, 20.3). A private Project
never appears (Req 20.4) and an empty list is returned when no Project is public
(Req 20.5).

The ranking is computed in a single SQL query rather than per-Project counts
(the project standards prefer SQL for set operations). ``kb_add_count`` is the
count of DISTINCT :class:`~app.models.Knowledge_Base` ``team_id`` among the
:class:`~app.models.KB_Node` rows whose ``paper_id`` equals the Project's
``paper_id``: a LEFT OUTER JOIN from Project to its Paper's KB_Nodes and on to
the owning Knowledge_Base keeps public Projects with no KB adds (count ``0``),
``GROUP BY`` collapses per Project, and the ``ORDER BY`` applies the
count-descending, recency-descending ranking. A final ``Project.id`` tiebreaker
makes the order deterministic when ``created_at`` ties (whole-second precision),
without disturbing the specified primary/secondary ordering.
"""

from datetime import datetime
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import col

from app.db import get_session
from app.deps import get_current_user
from app.models import (
    KB_Node,
    Knowledge_Base,
    Paper,
    Project,
    ProjectStatus,
    Report,
    Team,
    User,
)

router = APIRouter(tags=["feed"])


class FeedItemResponse(BaseModel):
    """One entry in the Home_Feed (Req 20.1, 20.2).

    ``id``, ``name`` and ``status`` identify the public Project, and ``kb_add_count`` is
    the number of distinct Teams that have added its Paper to their
    Knowledge_Base — the value the feed is ranked by.
    """

    id: UUID
    name: str
    status: ProjectStatus
    kb_add_count: int
    team_name: str
    """Name of the Team that owns the Project."""
    paper_title: str | None = None
    """The Paper's extracted title, or ``None`` when it has none."""
    created_at: datetime
    repo_url: str | None = None
    reproduced_count: int | None = None
    """How many experiments the agent's report marked reproduced (``None`` without a report)."""
    experiment_count: int | None = None
    """Reproduced plus not-reproduced experiments in the report (``None`` without a report)."""


def _paper_title(metadata: dict[str, Any] | None) -> str | None:
    """Return the Paper's extracted title when it is a non-empty string."""
    title = (metadata or {}).get("title")
    return title if isinstance(title, str) and title.strip() != "" else None


@router.get("/feed")
async def get_feed(
    _user: Annotated[User, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> list[FeedItemResponse]:
    """Return every public Project ranked by ``kb_add_count`` then recency.

    The acting User is resolved (the feed is public, so no Membership is
    required) and every Project with Visibility ``public`` is returned across
    all Teams (Req 20.1, 20.4). ``kb_add_count`` — the number of distinct Teams
    whose Knowledge_Base holds a KB_Node for the Project's Paper — is computed in
    SQL via a LEFT OUTER JOIN to KB_Node and its owning Knowledge_Base, so a
    public Project with no KB adds still appears with a count of ``0``. The
    result is ordered by ``kb_add_count`` descending, then ``created_at``
    descending as the tiebreaker (Req 20.2, 20.3), with ``Project.id`` as a
    final deterministic tiebreaker. An empty list is returned when no Project is
    public (Req 20.5).
    """
    # Labelled so each result row exposes it as ``row.kb_add_count``.
    kb_add_count = func.count(func.distinct(Knowledge_Base.team_id)).label("kb_add_count")
    reproduced = func.jsonb_array_length(Report.reproduced)
    # SQLAlchemy's select (SQLModel's typed overloads stop at four columns).
    statement = (
        select(
            col(Project.id),
            col(Project.name),
            col(Project.status),
            kb_add_count,
            col(Team.name).label("team_name"),
            col(Paper.extracted_metadata).label("paper_metadata"),
            col(Project.created_at),
            col(Project.repo_url),
            reproduced.label("reproduced_count"),
            (reproduced + func.jsonb_array_length(Report.not_reproduced)).label("experiment_count"),
        )
        .join(Team, col(Team.id) == Project.team_id)
        .join(Paper, col(Paper.id) == Project.paper_id)
        .outerjoin(KB_Node, col(KB_Node.paper_id) == Project.paper_id)
        .outerjoin(Knowledge_Base, col(Knowledge_Base.id) == KB_Node.knowledge_base_id)
        .outerjoin(Report, col(Report.project_id) == Project.id)
        .where(col(Project.visibility) == "public")
        .group_by(
            col(Project.id),
            col(Project.name),
            col(Project.status),
            col(Project.created_at),
            col(Project.repo_url),
            col(Team.id),
            col(Paper.id),
            col(Report.id),
        )
        .order_by(kb_add_count.desc(), col(Project.created_at).desc(), col(Project.id))
    )
    result = await session.execute(statement)
    return [
        FeedItemResponse(
            id=row.id,
            name=row.name,
            status=row.status,
            kb_add_count=row.kb_add_count,
            team_name=row.team_name,
            paper_title=_paper_title(row.paper_metadata),
            created_at=row.created_at,
            repo_url=row.repo_url,
            reproduced_count=row.reproduced_count,
            experiment_count=row.experiment_count,
        )
        for row in result.all()
    ]
