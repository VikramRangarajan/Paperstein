"""Project submission route.

``POST /api/teams/{team_id}/projects`` lets a team member submit a paper (and,
optionally, the GitHub repository that accompanies it) and creates the
team-owned :class:`~app.models.Project` that the reproduction pipeline then
drives (Req 1, 11.1, 11.2).

The request model validates its domain values with Pydantic semantic types at
the edge, so FastAPI returns a clean ``422`` before the handler runs and no
Project is created on bad input (Req 1.4, 1.5):

- ``source_ref`` is a constrained string of 1–2048 characters (Req 1.1);
- ``repository_url`` is optional and, when present, must match
  ``https://github.com/{owner}/{name}`` exactly. It is validated as a
  :class:`~pydantic.HttpUrl` (rejecting malformed input and unsafe schemes) and
  then matched against that pattern, parsing out the ``owner``/``name`` pair.

A member guard (:func:`~app.deps.require_team_member`) rejects non-members with
``403`` (Req 11.3). On a valid request the handler creates a
:class:`~app.models.Paper` (plus a :class:`~app.models.Repository_Reference`
when a repository URL is supplied) and a :class:`~app.models.Project` with
``status`` ``submitted``, the path team as its owner, ``created_by_user_id`` set
to the acting User, and the default ``private`` visibility — all in one
transaction. A persistence failure rolls the transaction back so no partial data
is left behind, surfaced as ``500`` (Req 1.6). On success it returns ``201`` with
the Project id and status and launches the reproduction pipeline through the
:func:`~app.pipeline.launch.launch_pipeline` seam (Req 1.3).
"""

import re
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import AfterValidator, BaseModel, Field, HttpUrl, model_validator
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_session
from app.deps import require_team_member
from app.models import Membership, Paper, Project, ProjectStatus, Repository_Reference
from app.pipeline.launch import launch_pipeline

router = APIRouter(tags=["projects"])

_GITHUB_URL_PATTERN = re.compile(r"^https://github\.com/(?P<owner>[^/?#]+)/(?P<name>[^/?#]+)$")


def _require_github_repo_url(value: HttpUrl) -> HttpUrl:
    """Require ``value`` to match ``https://github.com/{owner}/{name}`` exactly.

    Runs after :class:`~pydantic.HttpUrl` has validated the string as a URL, so
    this only enforces the extra GitHub shape (host, exactly two non-empty path
    segments, no query/fragment). A non-matching URL raises ``ValueError``,
    which Pydantic surfaces as a ``422`` with no Project created (Req 1.5).
    """
    if _GITHUB_URL_PATTERN.fullmatch(str(value)) is None:
        raise ValueError("repository_url must match https://github.com/{owner}/{name}")
    return value


type GitHubRepoUrl = Annotated[HttpUrl, AfterValidator(_require_github_repo_url)]


class ProjectSubmissionRequest(BaseModel):
    """Body of a project-submission request.

    ``source_ref`` is the opaque paper source reference, constrained to 1–2048
    characters (Req 1.1). ``repository_url`` is the optional GitHub repository
    that accompanies the paper, validated against
    ``https://github.com/{owner}/{name}`` by the :data:`GitHubRepoUrl` type
    (Req 1.2, 1.5). At least one of the two must be supplied; a request omitting
    both is rejected with ``422`` before the handler runs (Req 1.4).
    """

    source_ref: Annotated[str, Field(min_length=1, max_length=2048)] | None = None
    repository_url: GitHubRepoUrl | None = None

    @model_validator(mode="after")
    def _require_source_ref_or_repository(self) -> ProjectSubmissionRequest:
        """Reject a request that omits both ``source_ref`` and ``repository_url``."""
        if self.source_ref is None and self.repository_url is None:
            raise ValueError("either source_ref or repository_url is required")
        return self


class ProjectSubmissionResponse(BaseModel):
    """Payload returned when a Project is created (Req 1.3)."""

    id: UUID
    status: ProjectStatus


def _parse_github_repo(repository_url: HttpUrl) -> Repository_Reference:
    """Build a :class:`~app.models.Repository_Reference` from a GitHub URL.

    The URL is already validated to match ``https://github.com/{owner}/{name}``,
    so the pattern re-matches here and the ``owner``/``name`` groups are present.
    ``host_url`` stores the URL as a plain string, since Pydantic's
    :class:`~pydantic.HttpUrl` is a URL object rather than a ``str``.
    """
    match = _GITHUB_URL_PATTERN.fullmatch(str(repository_url))
    assert match is not None  # noqa: S101 - guaranteed by GitHubRepoUrl validation
    return Repository_Reference(
        host_url=str(repository_url),
        owner=match.group("owner"),
        name=match.group("name"),
    )


@router.post(
    "/teams/{team_id}/projects",
    status_code=status.HTTP_201_CREATED,
)
async def submit_project(
    team_id: UUID,
    payload: ProjectSubmissionRequest,
    membership: Annotated[Membership, Depends(require_team_member)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> ProjectSubmissionResponse:
    """Create a team-owned Project from a submission and launch the pipeline.

    The acting User is a member of ``team_id`` (enforced by
    :func:`~app.deps.require_team_member`, which returns their
    :class:`~app.models.Membership`; a non-member is rejected with ``403``). A
    :class:`~app.models.Paper` is created from ``source_ref`` and, when a
    repository URL is supplied, a :class:`~app.models.Repository_Reference` is
    persisted and associated with the Paper (Req 1.2). The
    :class:`~app.models.Project` is created with ``status`` ``submitted``, the
    path team as owner, ``created_by_user_id`` set to the acting User, and the
    default ``private`` visibility (Req 1.1, 11.1, 11.2). All inserts share one
    transaction; a failure rolls it back so no partial data remains (Req 1.6).

    On success the pipeline is launched for the new Project and a ``201`` with
    the Project id and status is returned (Req 1.3).

    Raises:
        HTTPException: ``500`` when persisting the submission fails; the
            transaction is rolled back first so no partial data is left behind
            (Req 1.6).
    """
    repository: Repository_Reference | None = None
    if payload.repository_url is not None:
        repository = _parse_github_repo(payload.repository_url)

    paper = Paper(source_ref=payload.source_ref or "")
    project = Project(
        name=payload.source_ref or str(payload.repository_url),
        team_id=team_id,
        paper_id=paper.id,
        created_by_user_id=membership.user_id,
    )
    try:
        if repository is not None:
            session.add(repository)
            paper.repository_reference_id = repository.id
        session.add(paper)
        session.add(project)
        await session.commit()
    except Exception as exc:
        await session.rollback()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to persist the project submission",
        ) from exc

    launch_pipeline(project.id)
    return ProjectSubmissionResponse(id=project.id, status=project.status)
