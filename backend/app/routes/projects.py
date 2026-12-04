"""Project submission and retrieval routes.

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

``GET /api/projects/{project_id}`` returns one Project's status and results with
an explicit typed response model (Req 5.1–5.5, 16.4). The id is parsed from the
path so a malformed id yields ``400`` (Req 5.7) and a well-formed but unknown id
yields ``404`` (Req 5.6). Access follows visibility: a ``private`` Project is
readable only by a member of its Owning_Team (``403`` otherwise), a ``public``
Project by any resolved User (Req 11.3, 11.4).

The results of a Project are readable by every reader the access rule admits:
the id, status, the associated Repository_Reference, the acquired ``repo_url``
when present (Req 5.2), the Fix_Records when ``completed`` (empty list when none,
Req 5.3), the ``error_message`` when ``failed`` (Req 5.4), the
``rejection_reason`` when ``rejected`` (Req 5.5), the persisted Report when one
exists (Req 16.4), and the ``paper_source_ref``, ``analysis`` and ``experiments``.
So a non-member reading a ``public`` Project sees the same results as a member.
Only the team-private operational fields (``activity`` and ``transcript_path``)
are members-only and stay ``None`` for a non-member (Req 11.4); the transcript
route is likewise members-only.

``GET /api/teams/{team_id}/projects`` is member-guarded and lists the team's
Projects as id/status summaries, returning an empty collection when none
(Req 5.8).
"""

import asyncio
import re
from datetime import datetime
from pathlib import Path
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import AfterValidator, BaseModel, Field, HttpUrl, model_validator
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.db import get_session
from app.deps import get_current_user, require_team_member
from app.knowledge import add_paper_to_kb, get_team_knowledge_base
from app.models import (
    AgentSession,
    Analysis_Result,
    Experiment,
    ExperimentRun,
    Fix_Record,
    Membership,
    Paper,
    Project,
    Project_Transcript,
    ProjectStatus,
    Report,
    Repository_Reference,
    User,
    Visibility,
)
from app.pipeline.launch import launch_pipeline
from app.routes.config import SUBMISSIONS_DISABLED_MESSAGE, submissions_enabled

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

    ``name`` is the human-readable project name shown in listings, a non-empty
    string of at most 200 characters. ``source_ref`` is the opaque paper source
    reference, constrained to 1–2048 characters (Req 1.1). ``repository_url`` is
    the optional GitHub repository that accompanies the paper, validated against
    ``https://github.com/{owner}/{name}`` by the :data:`GitHubRepoUrl` type
    (Req 1.2, 1.5). At least one of ``source_ref``/``repository_url`` must be
    supplied; a request omitting both is rejected with ``422`` before the
    handler runs (Req 1.4).
    """

    name: Annotated[str, Field(min_length=1, max_length=200)]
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
    default ``private`` visibility (Req 1.1, 11.1, 11.2).

    The Project's Paper is also auto-added to the owning Team's Knowledge Base as
    a :class:`~app.models.KB_Node` (plus its edges) within this *same*
    transaction (Req 14.1, 14.2): the Team's KB is resolved by lookup on the
    unique ``team_id`` (:func:`app.knowledge.get_team_knowledge_base` — never
    created here, the ``POST /api/teams`` transaction owns that) and the node /
    edges are staged alongside the Paper and Project. The KB add is transactional
    rather than best-effort on purpose: a KB-add failure must never leave a
    half-committed submission, so it fails the whole submission as the unchanged
    ``500`` and rolls back everything (no Project, no Paper, no KB_Node),
    consistent with the submission's atomic persistence contract (Req 1.6). All
    inserts share the one ``commit``; a failure rolls it back so no partial data
    remains.

    On success the pipeline is launched for the new Project and a ``201`` with
    the Project id and status is returned (Req 1.3). ``launch_pipeline`` runs
    after the single ``commit`` so the pipeline only starts once the submission
    (and its KB add) is durably persisted.

    Raises:
        HTTPException: ``503`` before anything is created when submissions are disabled
            (``PAPERSTEIN_SUBMISSIONS_ENABLED=false``, the hosted demo).
        HTTPException: ``500`` when persisting the submission (or its KB add)
            fails; the transaction is rolled back first so no partial data is
            left behind (Req 1.6).
    """
    if not submissions_enabled():
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, detail=SUBMISSIONS_DISABLED_MESSAGE
        )
    repository: Repository_Reference | None = None
    if payload.repository_url is not None:
        repository = _parse_github_repo(payload.repository_url)

    paper = Paper(source_ref=payload.source_ref or "")
    project = Project(
        name=payload.name,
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
        knowledge_base = await get_team_knowledge_base(session, team_id)
        await add_paper_to_kb(session, knowledge_base, paper)
        await session.commit()
    except HTTPException:
        # Let a defensive HTTPException (today only the missing-KB 500 from
        # get_team_knowledge_base) propagate with its own detail instead of being
        # rewritten to the generic 500 below. This branch deliberately does NOT
        # call session.rollback(): it can only be reached BEFORE session.commit()
        # has run (the KB lookup happens before the commit), so there is no
        # committed or partial data to undo, and the request-scoped AsyncSession
        # discards the uncommitted transaction when its `async with` context
        # manager closes. WARNING: if this handler is ever refactored so a commit
        # could precede an HTTPException, this branch MUST call rollback() first.
        raise
    except Exception as exc:
        await session.rollback()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to persist the project submission",
        ) from exc

    launch_pipeline(project.id, membership.user_id)
    return ProjectSubmissionResponse(id=project.id, status=project.status)


class RepositoryReferenceResponse(BaseModel):
    """The Repository_Reference associated with a Project's Paper (Req 5.1)."""

    id: UUID
    host_url: str
    owner: str
    name: str


class FixRecordResponse(BaseModel):
    """A single Fix_Record surfaced for a ``completed`` Project (Req 5.3)."""

    id: UUID
    category: str
    summary: str


class ReportResponse(BaseModel):
    """The Report persisted for a Project's terminal outcome (Req 16.4)."""

    id: UUID
    reproduced: list[UUID]
    not_reproduced: list[UUID]
    repo_url: str | None
    rejected_for_resources: bool
    rejection_reason: str | None
    summary: str


class ExperimentRunResponse(BaseModel):
    """One run of an Experiment: its variant, status, metrics, and timestamps."""

    id: UUID
    variant: Literal["baseline", "fixed"]
    status: str
    metrics: dict[str, float]
    created_at: datetime
    finished_at: datetime | None


class ExperimentResponse(BaseModel):
    """A paper-declared Experiment with the paper's numbers and its runs.

    ``reproduced`` is ``True``/``False`` when the Report lists the experiment as
    reproduced/not reproduced, else ``None``.
    """

    id: UUID
    name: str
    number: int
    hyperparameters: dict[str, Any]
    config_found: bool
    paper_metrics: dict[str, float]
    reproduced: bool | None
    runs: list[ExperimentRunResponse]


class ProjectDetailResponse(BaseModel):
    """Full retrieval payload for a single Project (Req 5.1–5.5, 16.4).

    ``visibility`` is the Project's current ``public``/``private`` setting, so a
    client (e.g. the edit form) can reflect the stored value without guessing.
    It is discovery-safe: the feed already reveals which Projects are public.
    ``repository_reference`` is the Repository_Reference associated with the
    Project's Paper, or ``None`` when the Paper links no repository. ``repo_url``
    is the acquired repository URL, included when present (Req 5.2).
    ``fix_records`` carries the Project's Fix_Records when its ``status`` is
    ``completed`` (an empty list when none) and is ``None`` otherwise (Req 5.3).
    ``error_message`` is populated when the Project ``failed`` (Req 5.4) and
    ``rejection_reason`` when it was ``rejected`` (Req 5.5). ``report`` is the
    persisted Report when one exists, else ``None`` (Req 16.4). ``paper_source_ref``,
    ``analysis`` (the Analysis_Result content, ``None`` when absent) and
    ``experiments`` (ordered by number then name) are results, readable by any
    reader of the Project. ``activity`` (the agent's current-activity line) and
    ``transcript_path`` (the live run transcript file) are team-private
    operational fields: members only, ``None`` for a non-member. ``can_manage`` is
    true exactly when the reader leads the owning Team, i.e. may PATCH/DELETE it.
    """

    id: UUID
    name: str
    status: ProjectStatus
    visibility: Visibility
    repository_reference: RepositoryReferenceResponse | None
    repo_url: str | None
    fix_records: list[FixRecordResponse] | None
    error_message: str | None
    rejection_reason: str | None
    report: ReportResponse | None
    activity: str | None = None
    transcript_path: str | None = None
    paper_source_ref: str = ""
    analysis: dict[str, Any] | None = None
    experiments: list[ExperimentResponse] = Field(default_factory=list)
    can_manage: bool = False


class ProjectSummaryResponse(BaseModel):
    """One entry in the team's Project collection: id, name, and status (Req 5.8)."""

    id: UUID
    name: str
    status: ProjectStatus


def _parse_project_id(project_id: str) -> UUID:
    """Parse ``project_id`` into a :class:`~uuid.UUID`, else raise ``400``.

    The route accepts the id as a plain ``str`` so a malformed identifier yields
    a ``400`` (Req 5.7) rather than FastAPI's default ``422`` for a non-UUID path
    param. A well-formed value is parsed here; an unknown-but-well-formed id is
    distinguished later as a ``404`` (Req 5.6).

    Raises:
        HTTPException: ``400`` when ``project_id`` is not a valid UUID.
    """
    try:
        return UUID(project_id)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Malformed project identifier",
        ) from exc


async def _get_repository_reference(
    session: AsyncSession, paper_id: UUID
) -> RepositoryReferenceResponse | None:
    """Return the Repository_Reference linked to ``paper_id``, or ``None``.

    Loads the Project's Paper to follow its optional
    ``repository_reference_id``; a Paper with no linked repository yields
    ``None`` (Req 5.1).
    """
    paper_result = await session.execute(select(Paper).where(Paper.id == paper_id))
    paper = paper_result.scalars().first()
    if paper is None or paper.repository_reference_id is None:
        return None
    repo_result = await session.execute(
        select(Repository_Reference).where(Repository_Reference.id == paper.repository_reference_id)
    )
    repository = repo_result.scalars().first()
    if repository is None:
        return None
    return RepositoryReferenceResponse(
        id=repository.id,
        host_url=repository.host_url,
        owner=repository.owner,
        name=repository.name,
    )


async def _get_fix_records(session: AsyncSession, project_id: UUID) -> list[FixRecordResponse]:
    """Return the Fix_Records for ``project_id`` as response models (Req 5.3)."""
    result = await session.execute(select(Fix_Record).where(Fix_Record.project_id == project_id))
    return [
        FixRecordResponse(id=record.id, category=record.category, summary=record.summary)
        for record in result.scalars().all()
    ]


async def _get_report(session: AsyncSession, project_id: UUID) -> ReportResponse | None:
    """Return the Project's Report as a response model, or ``None`` (Req 16.4)."""
    result = await session.execute(select(Report).where(Report.project_id == project_id))
    report = result.scalars().first()
    if report is None:
        return None
    return ReportResponse(
        id=report.id,
        reproduced=report.reproduced,
        not_reproduced=report.not_reproduced,
        repo_url=report.repo_url,
        rejected_for_resources=report.rejected_for_resources,
        rejection_reason=report.rejection_reason,
        summary=report.summary,
    )


async def _get_paper_source_ref(session: AsyncSession, paper_id: UUID) -> str:
    """Return the Paper's ``source_ref``, or ``""`` when the Paper is missing."""
    result = await session.execute(select(Paper).where(Paper.id == paper_id))
    paper = result.scalars().first()
    return paper.source_ref if paper is not None else ""


async def _get_analysis(session: AsyncSession, project_id: UUID) -> dict[str, Any] | None:
    """Return the Project's Analysis_Result content, or ``None`` when absent."""
    result = await session.execute(
        select(Analysis_Result).where(Analysis_Result.project_id == project_id)
    )
    analysis = result.scalars().first()
    return analysis.content if analysis is not None else None


async def _get_experiments(
    session: AsyncSession, project_id: UUID, report: ReportResponse | None
) -> list[ExperimentResponse]:
    """Return the Project's Experiments with their runs, ordered for display.

    Experiments are ordered by ``number`` then ``name`` and each one's runs by
    ``created_at``. Runs are queried per experiment (equality ``WHERE``) and the
    ordering is applied in Python, which suits demo-scale data.
    """
    result = await session.execute(select(Experiment).where(Experiment.project_id == project_id))
    experiments = sorted(result.scalars().all(), key=lambda e: (e.number, e.name))
    responses: list[ExperimentResponse] = []
    for experiment in experiments:
        run_result = await session.execute(
            select(ExperimentRun).where(ExperimentRun.experiment_id == experiment.id)
        )
        runs = sorted(run_result.scalars().all(), key=lambda r: r.created_at)
        reproduced: bool | None = None
        if report is not None and experiment.id in report.reproduced:
            reproduced = True
        elif report is not None and experiment.id in report.not_reproduced:
            reproduced = False
        responses.append(
            ExperimentResponse(
                id=experiment.id,
                name=experiment.name,
                number=experiment.number,
                hyperparameters=experiment.hyperparameters,
                config_found=experiment.config_found,
                paper_metrics=experiment.paper_metrics,
                reproduced=reproduced,
                runs=[
                    ExperimentRunResponse(
                        id=run.id,
                        variant=run.variant,
                        status=run.status,
                        metrics=run.metrics,
                        created_at=run.created_at,
                        finished_at=run.finished_at,
                    )
                    for run in runs
                ],
            )
        )
    return responses


@router.get("/projects/{project_id}")
async def get_project(
    project_id: str,
    user: Annotated[User, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> ProjectDetailResponse:
    """Return a single Project's status and results, enforcing access.

    ``project_id`` is parsed from the path: a malformed id yields ``400``
    (Req 5.7) and a well-formed but unknown id yields ``404`` (Req 5.6). Access
    follows visibility (Req 11.3, 11.4): a ``private`` Project is readable only
    by a member of its Owning_Team (otherwise ``403``), while a ``public``
    Project is readable by any resolved User.

    The acting User's Membership in the Owning_Team is resolved once. Results
    are public to every reader who passes the access check: the Project id,
    status, Repository_Reference, ``repo_url`` when present (Req 5.2), the
    Fix_Records when ``completed`` (empty list when none, Req 5.3), the
    ``error_message`` when ``failed`` (Req 5.4), the ``rejection_reason`` when
    ``rejected`` (Req 5.5), the persisted Report when one exists (Req 16.4), and
    ``paper_source_ref``, ``analysis`` and ``experiments``. Only ``activity``
    and ``transcript_path`` are team-private: they are returned to members and
    withheld (``None``) from a non-member of a public Project (Req 11.4).

    Raises:
        HTTPException: ``400`` on a malformed id, ``404`` on an unknown id, or
            ``403`` when the acting User may not read a private Project.
    """
    parsed_id = _parse_project_id(project_id)
    result = await session.execute(select(Project).where(Project.id == parsed_id))
    project = result.scalars().first()
    if project is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Project not found",
        )

    membership_result = await session.execute(
        select(Membership).where(
            Membership.user_id == user.id,
            Membership.team_id == project.team_id,
        )
    )
    membership = membership_result.scalars().first()
    is_member = membership is not None
    if project.visibility == "private" and not is_member:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Not a member of this project's team",
        )

    repository_reference = await _get_repository_reference(session, project.paper_id)

    fix_records = (
        await _get_fix_records(session, project.id) if project.status == "completed" else None
    )
    error_message = project.error_message if project.status == "failed" else None
    rejection_reason = project.rejection_reason if project.status == "rejected" else None
    report = await _get_report(session, project.id)
    paper_source_ref = await _get_paper_source_ref(session, project.paper_id)
    analysis = await _get_analysis(session, project.id)
    experiments = await _get_experiments(session, project.id, report)

    return ProjectDetailResponse(
        id=project.id,
        name=project.name,
        status=project.status,
        visibility=project.visibility,
        repository_reference=repository_reference,
        repo_url=project.repo_url,
        fix_records=fix_records,
        error_message=error_message,
        rejection_reason=rejection_reason,
        report=report,
        activity=project.activity if is_member else None,
        transcript_path=project.transcript_path if is_member else None,
        paper_source_ref=paper_source_ref,
        analysis=analysis,
        experiments=experiments,
        can_manage=membership is not None and membership.role == "leader",
    )


_TRANSCRIPT_MAX_BYTES = 200_000


class TranscriptResponse(BaseModel):
    """The tail of a Project's run transcript (at most the last 200_000 bytes)."""

    path: str
    content: str
    truncated: bool


def _tail_text(text: str) -> tuple[str, bool]:
    """Return the last ``_TRANSCRIPT_MAX_BYTES`` of ``text`` (UTF-8) and whether it was cut."""
    data = text.encode("utf-8")
    if len(data) <= _TRANSCRIPT_MAX_BYTES:
        return text, False
    return data[-_TRANSCRIPT_MAX_BYTES:].decode("utf-8", errors="replace"), True


def _read_transcript_tail(path: Path) -> tuple[str, bool] | None:
    """Read up to the last ``_TRANSCRIPT_MAX_BYTES`` of ``path``, or ``None`` if missing."""
    try:
        with path.open("rb") as handle:
            size = handle.seek(0, 2)
            truncated = size > _TRANSCRIPT_MAX_BYTES
            handle.seek(max(0, size - _TRANSCRIPT_MAX_BYTES))
            data = handle.read()
    except OSError:
        return None
    return data.decode("utf-8", errors="replace"), truncated


@router.get("/projects/{project_id}/transcript")
async def get_project_transcript(
    project_id: str,
    user: Annotated[User, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> TranscriptResponse:
    """Return the tail of the Project's run transcript (owning-team members only).

    A stored copy (:class:`~app.models.Project_Transcript`) is served first, so a
    hosted deployment without the agent's files still has transcripts; otherwise
    the file is the ``transcript_path`` stored on the Project. No path is taken
    from the client.

    Raises:
        HTTPException: ``400`` malformed id, ``404`` unknown Project / no
            transcript recorded / file missing, ``403`` for a non-member.
    """
    parsed_id = _parse_project_id(project_id)
    result = await session.execute(select(Project).where(Project.id == parsed_id))
    project = result.scalars().first()
    if project is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Project not found")
    membership_result = await session.execute(
        select(Membership).where(
            Membership.user_id == user.id,
            Membership.team_id == project.team_id,
        )
    )
    if membership_result.scalars().first() is None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Not a member of this project's team",
        )
    stored_result = await session.execute(
        select(Project_Transcript).where(Project_Transcript.project_id == project.id)
    )
    stored = stored_result.scalars().first()
    if stored is not None:
        content, truncated = _tail_text(stored.content)
        path = project.transcript_path or f"transcripts/{project.id}.md"
        return TranscriptResponse(path=path, content=content, truncated=truncated)
    if project.transcript_path is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="This project has no transcript",
        )
    tail = await asyncio.to_thread(_read_transcript_tail, Path(project.transcript_path))
    if tail is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="The transcript file is missing",
        )
    content, truncated = tail
    return TranscriptResponse(path=project.transcript_path, content=content, truncated=truncated)


@router.get("/teams/{team_id}/projects")
async def list_team_projects(
    team_id: UUID,
    membership: Annotated[Membership, Depends(require_team_member)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> list[ProjectSummaryResponse]:
    """Return the Projects owned by ``team_id`` as id/status summaries.

    The route is member-guarded (:func:`~app.deps.require_team_member`), so a
    non-member is rejected with ``403`` before any query runs. Each Project
    owned by the team of which the acting User is a member is returned with its
    id and status; an empty collection is returned when the team owns no Project
    (Req 5.8).
    """
    result = await session.execute(select(Project).where(Project.team_id == team_id))
    return [
        ProjectSummaryResponse(id=project.id, name=project.name, status=project.status)
        for project in result.scalars().all()
    ]


async def _load_project_for_leader(session: AsyncSession, project_id: str, user: User) -> Project:
    """Load a Project and require the acting User to lead its owning Team.

    Shared by the project update and delete routes, which are keyed by project
    id (the owning team is not in the path). Resolves the Project, then the
    acting User's Membership in its Team, and enforces the ``leader`` role.

    Raises:
        HTTPException: ``400`` on a malformed id, ``404`` on an unknown Project,
            ``403`` when the acting User is not the owning Team's leader.
    """
    parsed_id = _parse_project_id(project_id)
    result = await session.execute(select(Project).where(Project.id == parsed_id))
    project = result.scalars().first()
    if project is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Project not found")
    membership_result = await session.execute(
        select(Membership).where(
            Membership.user_id == user.id, Membership.team_id == project.team_id
        )
    )
    membership = membership_result.scalars().first()
    if membership is None or membership.role != "leader":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only the owning team's leader may modify this project",
        )
    return project


class ProjectUpdateRequest(BaseModel):
    """Body of a project update: an optional new ``name`` and/or ``visibility``.

    Both fields are optional so a caller can change either independently, but at
    least one must be supplied, else the request is a no-op and rejected ``422``.
    """

    name: Annotated[str, Field(min_length=1, max_length=200)] | None = None
    visibility: Visibility | None = None

    @model_validator(mode="after")
    def _require_at_least_one(self) -> ProjectUpdateRequest:
        if self.name is None and self.visibility is None:
            raise ValueError("at least one of name or visibility is required")
        return self


@router.patch("/projects/{project_id}")
async def update_project(
    project_id: str,
    payload: ProjectUpdateRequest,
    user: Annotated[User, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> ProjectSummaryResponse:
    """Update a Project's ``name`` and/or ``visibility`` (owning-team leader only).

    Raises:
        HTTPException: ``400`` malformed id, ``404`` unknown Project, ``403``
            non-leader, ``422`` when neither field is supplied, ``500`` on a
            persistence failure (rolled back).
    """
    project = await _load_project_for_leader(session, project_id, user)
    if payload.name is not None:
        project.name = payload.name
    if payload.visibility is not None:
        project.visibility = payload.visibility
    try:
        session.add(project)
        await session.commit()
    except Exception as exc:
        await session.rollback()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to update the project",
        ) from exc
    return ProjectSummaryResponse(id=project.id, name=project.name, status=project.status)


async def _delete_project_rows(
    session: AsyncSession, model: type, column: object, pid: UUID
) -> None:
    """Delete every ``model`` row whose ``column`` equals ``pid`` (one by one)."""
    result = await session.execute(select(model).where(column == pid))
    for row in result.scalars().all():
        await session.delete(row)


@router.delete("/projects/{project_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_project(
    project_id: str,
    user: Annotated[User, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> None:
    """Delete a Project and its owned rows (owning-team leader only).

    Cascades to the Project's analyses, fix records, report, agent sessions, and
    experiments (with their runs), leaf-first, since the schema has no SQL
    cascade. The Project's Paper is team/project-agnostic and left in place.

    Raises:
        HTTPException: ``400`` malformed id, ``404`` unknown Project, ``403``
            non-leader, ``500`` on a persistence failure (rolled back).
    """
    project = await _load_project_for_leader(session, project_id, user)
    try:
        experiment_result = await session.execute(
            select(Experiment.id).where(Experiment.project_id == project.id)
        )
        for experiment_id in list(experiment_result.scalars().all()):
            await _delete_project_rows(
                session, ExperimentRun, ExperimentRun.experiment_id, experiment_id
            )
            await _delete_project_rows(session, Experiment, Experiment.id, experiment_id)
        await _delete_project_rows(session, Analysis_Result, Analysis_Result.project_id, project.id)
        await _delete_project_rows(session, Fix_Record, Fix_Record.project_id, project.id)
        await _delete_project_rows(session, Report, Report.project_id, project.id)
        await _delete_project_rows(session, AgentSession, AgentSession.project_id, project.id)
        await _delete_project_rows(
            session, Project_Transcript, Project_Transcript.project_id, project.id
        )
        await session.delete(project)
        await session.commit()
    except Exception as exc:
        await session.rollback()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to delete the project",
        ) from exc
