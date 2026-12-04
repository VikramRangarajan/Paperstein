"""Domain value sets and shared column defaults for the data model.

Fixed value sets are expressed as ``Literal`` type aliases rather than enums
(per the project's Python standards): they need no imports at the use site,
persist as plain strings, and let the type checker narrow the unions precisely
with exhaustiveness checking. SQLModel table columns store them as ``str`` and
validate the allowed values at the Pydantic/request layer.

The default helpers here (:func:`uuid_pk` for primary keys and
:func:`utc_now` for ``created_at``-style timestamps) are the single source of
truth reused by the SQLModel entities defined in later tasks, so every table
generates identifiers and timestamps the same way.
"""

from datetime import UTC, datetime
from typing import Any, Literal
from uuid import UUID, uuid4

from pgvector.sqlalchemy import Vector
from pydantic import BaseModel
from sqlalchemy import Column, String, Text
from sqlalchemy.dialects.postgresql import JSONB
from sqlmodel import Field, SQLModel, UniqueConstraint
from sqlmodel import Relationship as ORMRelationship

type Role = Literal["leader", "member"]
type Visibility = Literal["public", "private"]
type ProjectStatus = Literal[
    "submitted",
    "running",
    "completed",
    "failed",
    "rejected",
]
type FixCategory = Literal[
    "dependencies",
    "structure",
    "documentation",
    "entry_point",
    "reproducibility",
]
type RunVariant = Literal["baseline", "fixed"]
type RunStatus = Literal["queued", "running", "succeeded", "failed"]
type Relationship = Literal["author", "keyword", "semantic"]


def uuid_pk() -> UUID:
    """Return a fresh random UUID4 for use as a primary-key default.

    Each call yields a distinct version-4 UUID, so SQLModel entities can use it
    as a ``default_factory`` to generate identifiers without a database round
    trip.
    """
    return uuid4()


def utc_now() -> datetime:
    """Return the current timezone-aware UTC time at ≥1s precision.

    The result is always timezone-aware (``tzinfo`` is :data:`~datetime.UTC`)
    and truncated to whole seconds, so ``created_at``-style columns store a
    consistent, second-precision UTC timestamp regardless of the host clock's
    sub-second resolution.
    """
    return datetime.now(UTC).replace(microsecond=0)


class RunSpec(BaseModel):
    """The agent-owned workload for one :class:`ExperimentRun` — *only* the workload.

    A RunSpec describes **what** to run, never **how much compute** it may use.
    The agent (a later, trusted PR that fills this via MCP) supplies exactly
    three things and nothing about resources:

    * ``setup`` — shell command lines run first, in order, to prepare the
      environment (install dependencies, download data, ...). Defaults to an
      empty list when no preparation is needed.
    * ``run`` — shell command lines that run the experiment, executed in order
      after ``setup`` succeeds.
    * ``metrics_path`` — the path, relative to the run's ``repo_dir``, where the
      experiment writes its ``{"name": number}`` metrics JSON (the same
      ``name -> number`` contract the default ``metrics.json`` follows).

    Compute policy — CPU/memory/wall-clock — is Paperstein's and lives in the
    server-owned ``ResourceEnvelope`` (see :mod:`app.pipeline.cpu_worker`); a
    RunSpec never carries it. The commands are intentionally *shell* lines, so
    the worker runs them through a shell in the repo working directory under the
    server's wall-clock and memory bounds, never as root. This is a plain
    Pydantic model (not a table); it is serialized onto
    :attr:`ExperimentRun.run_spec` as a JSONB document.
    """

    setup: list[str] = Field(default_factory=list)
    run: list[str]
    metrics_path: str


class User(SQLModel, table=True):
    """A persisted actor: the unit of attribution, never of ownership.

    A User carries a UUID4 primary key (its ``uid``), a display ``name``, a
    unique ``username`` used to log in, and a bcrypt ``password_hash`` (never the
    plaintext, and never serialized to a client). A single User may hold
    :class:`Membership` in many Teams, so the identity lives here while access is
    decided per Team on the Membership.

    SQLModel derives the ``user`` table name from the class name.
    """

    id: UUID = Field(default_factory=uuid_pk, primary_key=True)
    name: str
    username: str = Field(index=True, unique=True, min_length=1)
    password_hash: str
    created_at: datetime = Field(default_factory=utc_now)


class Team(SQLModel, table=True):
    """The ownership and access boundary.

    A Team owns Projects and exactly one Knowledge Base and has one or more
    members (a solo User is a Team of one). Ownership of every valuable artifact
    resolves to a Team; the acting User reaches it through a :class:`Membership`.

    SQLModel derives the ``team`` table name from the class name.
    """

    id: UUID = Field(default_factory=uuid_pk, primary_key=True)
    name: str
    created_at: datetime = Field(default_factory=utc_now)


class Membership(SQLModel, table=True):
    """A persisted association between a :class:`User` and a :class:`Team`.

    The ``role`` lives on the Membership (not the User), so the same User may be
    a ``leader`` in one Team and a ``member`` in another. It is typed as
    :data:`Role` for precise narrowing but persisted as a plain ``str`` column.
    The ``(user_id, team_id)`` pair is unique: a User joins a given Team at most
    once. SQLModel derives the ``membership`` table name from the class name.
    """

    __table_args__ = (UniqueConstraint("user_id", "team_id", name="uq_membership_user_team"),)

    id: UUID = Field(default_factory=uuid_pk, primary_key=True)
    user_id: UUID = Field(foreign_key="user.id", index=True)
    team_id: UUID = Field(foreign_key="team.id", index=True)
    # Typed as ``Role`` for precise narrowing but persisted as a plain string
    # column; SQLModel cannot map a ``Literal`` alias to a column type itself.
    role: Role = Field(default="member", sa_type=String)
    # Parent links exist so SQLAlchemy inserts a new Team before rows that
    # reference it in the same flush. Without a relationship it has no ordering
    # information and may insert the child first, violating the foreign key.
    team: Team = ORMRelationship()


class Repository_Reference(SQLModel, table=True):  # noqa: N801
    """A reference to a source code repository on a hosting provider.

    A Repository_Reference records the ``host_url`` and the ``owner``/``name``
    pair that together identify a repository (its canonical URL matches
    ``https://github.com/{owner}/{name}``). A :class:`Paper` points at one of
    these when the paper's authors published accompanying code.

    SQLModel derives the ``repository_reference`` table name from the class
    name.
    """

    id: UUID = Field(default_factory=uuid_pk, primary_key=True)
    host_url: str
    owner: str
    name: str


class Paper(SQLModel, table=True):
    """A submitted paper and the metadata extracted from it.

    A Paper carries the opaque ``source_ref`` the submitter provided (a URL or
    identifier), the ``extracted_metadata`` the pipeline parses out of it (a
    JSONB document), and an optional link to the :class:`Repository_Reference`
    for any accompanying code. The repository reference is nullable: a paper may
    have no published code.

    SQLModel derives the ``paper`` table name from the class name.
    """

    id: UUID = Field(default_factory=uuid_pk, primary_key=True)
    source_ref: str
    extracted_metadata: dict[str, Any] = Field(
        default_factory=dict, sa_column=Column(JSONB, nullable=False)
    )
    repository_reference_id: UUID | None = Field(
        default=None, foreign_key="repository_reference.id", index=True
    )
    # Insert-ordering link (see Membership.team).
    repository_reference: Repository_Reference | None = ORMRelationship()


class Project(SQLModel, table=True):
    """A team-owned reproduction effort for a single :class:`Paper`.

    A Project belongs to exactly one owning Team (``team_id``), targets one
    ``paper_id``, and records the User who submitted it (``created_by_user_id``,
    the attribution required by Req 11.1). Its ``visibility`` defaults to
    ``private`` (Req 11.2) and its ``status`` tracks the reproduction pipeline;
    both are typed as their :data:`Visibility`/:data:`ProjectStatus` ``Literal``
    aliases for precise narrowing but persisted as plain ``str`` columns. The
    status collapses to ``submitted → running → completed | failed | rejected``:
    ``running`` is the single active state the long-running coding agent drives
    everything in, and ``completed``/``failed``/``rejected`` are the absorbing
    terminals.

    ``repo_url`` holds the repository the agent acquires or creates;
    ``error_message`` is set when the Project ``failed`` and ``rejection_reason``
    when it was ``rejected`` for a capability gap. ``activity`` is a short,
    nullable free-text "current activity" line the agent/orchestrator updates as
    the run progresses (e.g. "analyzing paper", "running experiment 2") so the UI
    can surface live progress; it is advisory only and never drives the status
    machine. ``transcript_path`` is the nullable filesystem path of the per-run
    markdown transcript the orchestrator live-streams the agent's stdout/stderr
    into (the same file-pointer pattern as an ExperimentRun's ``artifact_ref``),
    so a run can be watched in near-real-time and a crash leaves a partial
    transcript. Free-form ``metadata`` is a JSONB document stored under the
    ``metadata`` column but exposed as the ``project_metadata`` attribute, since
    SQLModel reserves the ``metadata`` name on model classes.

    SQLModel derives the ``project`` table name from the class name.
    """

    id: UUID = Field(default_factory=uuid_pk, primary_key=True)
    name: str
    team_id: UUID = Field(foreign_key="team.id", index=True)
    paper_id: UUID = Field(foreign_key="paper.id", index=True)
    created_by_user_id: UUID = Field(foreign_key="user.id", index=True)
    # Typed as the ``Literal`` aliases for narrowing but persisted as plain
    # string columns; SQLModel cannot map a ``Literal`` alias to a column type.
    visibility: Visibility = Field(default="private", sa_type=String)
    status: ProjectStatus = Field(default="submitted", sa_type=String)
    repo_url: str | None = None
    error_message: str | None = None
    rejection_reason: str | None = None
    # A short human-readable "current activity" line the agent/orchestrator
    # updates as the run progresses, for the live-progress UI. Advisory only:
    # nullable and never consulted by the status machine.
    activity: str | None = None
    # Filesystem path of the per-run markdown transcript the orchestrator
    # live-streams the agent's stdout/stderr into (see app.pipeline.transcript).
    # Nullable until a run starts; the same file-pointer pattern as an
    # ExperimentRun's artifact_ref.
    transcript_path: str | None = None
    # ``metadata`` is reserved by SQLModel, so the Python attribute is
    # ``project_metadata`` while the DB column keeps the ``metadata`` name.
    project_metadata: dict[str, Any] = Field(
        default_factory=dict, sa_column=Column("metadata", JSONB, nullable=False)
    )
    created_at: datetime = Field(default_factory=utc_now)
    # Insert-ordering link (see Membership.team).
    paper: Paper = ORMRelationship()


class Analysis_Result(SQLModel, table=True):  # noqa: N801
    """The structured analysis the pipeline extracts for a :class:`Project`.

    An Analysis_Result belongs to exactly one Project (``project_id``) and holds
    the analysis ``content`` as a JSONB document conforming to the analysis
    schema (Req 2.3, 8.5). A Project has at most one Analysis_Result; no partial
    result is persisted when the agent returns malformed output.

    SQLModel derives the ``analysis_result`` table name from the class name.
    """

    id: UUID = Field(default_factory=uuid_pk, primary_key=True)
    project_id: UUID = Field(foreign_key="project.id", index=True)
    content: dict[str, Any] = Field(default_factory=dict, sa_column=Column(JSONB, nullable=False))


class Fix_Record(SQLModel, table=True):  # noqa: N801
    """A single fix the agent reports it applied to a :class:`Project`.

    A Fix_Record belongs to one Project (``project_id``), carries a
    ``category`` typed as :data:`FixCategory` for precise narrowing but
    persisted as a plain ``str`` column, and a ``summary`` of the change. The
    summary is a non-empty string of at most 500 characters: the length ceiling
    is pinned on the column, and the non-empty/length validation is enforced on
    the request model at the edge.

    SQLModel derives the ``fix_record`` table name from the class name.
    """

    id: UUID = Field(default_factory=uuid_pk, primary_key=True)
    project_id: UUID = Field(foreign_key="project.id", index=True)
    # Typed as the ``FixCategory`` alias for narrowing but persisted as a plain
    # string column; SQLModel cannot map a ``Literal`` alias to a column type.
    category: FixCategory = Field(sa_type=String)
    summary: str = Field(max_length=500)
    created_at: datetime = Field(default_factory=utc_now)


class AgentSession(SQLModel, table=True):
    """A persisted record of one coding-agent run for a :class:`Project`.

    An AgentSession keys on its UUID4 ``id`` (the ``session_id``), is scoped to
    a Project (``project_id``) and its owning Team (``team_id``), and records
    the User who started it (``started_by_user_id``, the attribution required by
    Req 13.1). ``started_at`` is a UTC timestamp and ``agent_metadata`` is a
    JSONB document capturing the coding-agent run metadata (e.g. Kiro CLI
    session details).

    ``agent_metadata`` is a normal attribute: unlike ``metadata`` it does not
    collide with SQLModel's reserved attribute name.

    SQLModel derives the ``agentsession`` table name from the class name.
    """

    id: UUID = Field(default_factory=uuid_pk, primary_key=True)
    project_id: UUID = Field(foreign_key="project.id", index=True)
    team_id: UUID = Field(foreign_key="team.id", index=True)
    started_by_user_id: UUID = Field(foreign_key="user.id", index=True)
    started_at: datetime = Field(default_factory=utc_now)
    agent_metadata: dict[str, Any] = Field(
        default_factory=dict, sa_column=Column(JSONB, nullable=False)
    )


class Experiment(SQLModel, table=True):
    """A single paper-declared experiment attached to a :class:`Project`.

    An Experiment belongs to one Project (``project_id``), carries a human
    ``name`` and the paper's ``number`` for it, its ``hyperparameters`` as a
    JSONB document, and ``config_found`` recording whether a matching repo
    config was located. One Experiment exists per paper-declared experiment.

    SQLModel derives the ``experiment`` table name from the class name.
    """

    id: UUID = Field(default_factory=uuid_pk, primary_key=True)
    project_id: UUID = Field(foreign_key="project.id", index=True)
    name: str
    number: int
    hyperparameters: dict[str, Any] = Field(
        default_factory=dict, sa_column=Column(JSONB, nullable=False)
    )
    config_found: bool = False
    # What the paper itself reports for this experiment, using the same metric
    # names and scale as the run's metrics.json (so they are directly comparable).
    paper_metrics: dict[str, float] = Field(
        default_factory=dict, sa_column=Column(JSONB, nullable=False)
    )


class ExperimentRun(SQLModel, table=True):
    """One execution of an :class:`Experiment` in a given variant.

    An ExperimentRun belongs to one Experiment (``experiment_id``) and records
    its ``variant`` (``baseline`` = acquired code, ``fixed`` = reproduced code)
    and ``status``, both typed as their :data:`RunVariant`/:data:`RunStatus`
    aliases for narrowing but persisted as plain ``str`` columns. ``metrics`` is
    a JSONB map of named metrics to float values, ``artifact_ref`` is an
    optional stdout/artifact pointer (the per-run log FILE path the worker
    writes), ``created_at`` is set on creation and ``finished_at`` once the run
    completes (``None`` until then).

    ``run_spec`` is an optional serialized :class:`RunSpec` (a nullable JSONB
    document) carrying the agent-owned workload — ``setup``/``run`` shell command
    lines and the ``metrics_path``. The agent sets it (via MCP) in a later PR;
    ``None`` means the run uses the default experiment contract
    (``python experiment.py --experiment-id <id> --variant <variant>`` writing
    ``metrics.json``) rather than a custom run-spec.

    SQLModel derives the ``experimentrun`` table name from the class name.
    """

    id: UUID = Field(default_factory=uuid_pk, primary_key=True)
    experiment_id: UUID = Field(foreign_key="experiment.id", index=True)
    # Typed as the ``Literal`` aliases for narrowing but persisted as plain
    # string columns; SQLModel cannot map a ``Literal`` alias to a column type.
    variant: RunVariant = Field(sa_type=String)
    status: RunStatus = Field(default="queued", sa_type=String)
    metrics: dict[str, float] = Field(default_factory=dict, sa_column=Column(JSONB, nullable=False))
    artifact_ref: str | None = None
    # The serialized agent-owned RunSpec, or None for the default experiment
    # contract. Nullable JSONB, mirroring the file's other JSONB columns.
    run_spec: dict[str, Any] | None = Field(default=None, sa_column=Column(JSONB, nullable=True))
    created_at: datetime = Field(default_factory=utc_now)
    finished_at: datetime | None = None


class Report(SQLModel, table=True):
    """The one persisted summary of a :class:`Project`'s terminal outcome.

    A Report belongs to exactly one Project (``project_id`` is unique: one
    report per project). ``reproduced`` and ``not_reproduced`` are JSONB lists
    of the Experiment ids on each side of the per-metric comparison. ``repo_url``
    is the cleaned repository URL. When the Project was ``rejected`` for a
    capability gap, ``rejected_for_resources`` is set with a ``rejection_reason``
    so the Report can state the paper was rejected for lack of compute.
    ``summary`` is the human-readable summary and ``created_at`` the creation
    time.

    SQLModel derives the ``report`` table name from the class name.
    """

    id: UUID = Field(default_factory=uuid_pk, primary_key=True)
    project_id: UUID = Field(foreign_key="project.id", index=True, unique=True)
    reproduced: list[UUID] = Field(default_factory=list, sa_column=Column(JSONB, nullable=False))
    not_reproduced: list[UUID] = Field(
        default_factory=list, sa_column=Column(JSONB, nullable=False)
    )
    repo_url: str | None = None
    rejected_for_resources: bool = False
    rejection_reason: str | None = None
    summary: str = ""
    created_at: datetime = Field(default_factory=utc_now)


class Project_Transcript(SQLModel, table=True):  # noqa: N801
    """A stored copy of a :class:`Project`'s run transcript.

    The agent runner writes the live transcript to a local file
    (``Project.transcript_path``). A deployment without that file system (a hosted
    copy of the data) reads the transcript from this row instead, so a project's
    transcript survives being moved to another machine. ``content`` is the
    transcript text and ``project_id`` is the key (one transcript per project).

    SQLModel derives the ``project_transcript`` table name from the class name.
    """

    project_id: UUID = Field(foreign_key="project.id", primary_key=True)
    content: str = Field(sa_column=Column(Text, nullable=False))
    updated_at: datetime = Field(default_factory=utc_now)


class Knowledge_Base(SQLModel, table=True):  # noqa: N801
    """The single Knowledge Base owned by a :class:`Team`.

    A Knowledge_Base belongs to exactly one Team (``team_id`` is unique: one KB
    per team, Req 14.1). Its :class:`KB_Node` members reference the Papers the
    team has added, and :class:`KB_Edge` rows record the relationships the
    edge-builder seam derives between them.

    SQLModel derives the ``knowledge_base`` table name from the class name.
    """

    id: UUID = Field(default_factory=uuid_pk, primary_key=True)
    team_id: UUID = Field(foreign_key="team.id", index=True, unique=True)
    # Insert-ordering link (see Membership.team).
    team: Team = ORMRelationship()


class KB_Node(SQLModel, table=True):  # noqa: N801
    """A :class:`Paper` added to a :class:`Knowledge_Base`.

    A KB_Node belongs to one Knowledge_Base (``knowledge_base_id``) and
    references one :class:`Paper` (``paper_id``). Its ``embedding`` is a pgvector
    ``Vector`` column holding the Paper-text embedding used for semantic search
    and RAG (Req 14.2, 14.3, 14.5); the dimension is left unspecified so any
    EmbeddingService provider's output width fits. A node referencing a public
    Project's Paper is how a team "adds" that paper to its KB.

    SQLModel derives the ``kb_node`` table name from the class name.
    """

    id: UUID = Field(default_factory=uuid_pk, primary_key=True)
    knowledge_base_id: UUID = Field(foreign_key="knowledge_base.id", index=True)
    paper_id: UUID = Field(foreign_key="paper.id", index=True)
    # pgvector column: SQLModel cannot infer a column type for the embedding, so
    # the pgvector ``Vector`` type is supplied explicitly as the SA column.
    embedding: list[float] = Field(sa_column=Column(Vector(), nullable=False))
    # Insert-ordering links (see Membership.team).
    knowledge_base: Knowledge_Base = ORMRelationship()
    paper: Paper = ORMRelationship()


class KB_Edge(SQLModel, table=True):  # noqa: N801
    """A relationship between two :class:`KB_Node` papers in a KB.

    A KB_Edge belongs to one Knowledge_Base (``knowledge_base_id``) and connects
    a source node (``src_node_id``) to a destination node (``dst_node_id``), both
    FKs to :class:`KB_Node`. ``relationship`` is typed as the :data:`Relationship`
    alias (``"author" | "keyword" | "semantic"``) for precise narrowing but
    persisted as a plain ``str`` column, and ``weight`` is an optional edge
    weight (e.g. the semantic similarity score), ``None`` for author/keyword
    edges that carry no score (Req 14.4). Produced by the edge-builder seam.

    SQLModel derives the ``kb_edge`` table name from the class name.
    """

    id: UUID = Field(default_factory=uuid_pk, primary_key=True)
    knowledge_base_id: UUID = Field(foreign_key="knowledge_base.id", index=True)
    src_node_id: UUID = Field(foreign_key="kb_node.id", index=True)
    dst_node_id: UUID = Field(foreign_key="kb_node.id", index=True)
    # Typed as the ``Relationship`` alias for narrowing but persisted as a plain
    # string column; SQLModel cannot map a ``Literal`` alias to a column type.
    relationship: Relationship = Field(sa_type=String)
    weight: float | None = None
    # Insert-ordering links (see Membership.team). Two FKs point at kb_node, so
    # each link names the column it follows.
    src_node: KB_Node = ORMRelationship(
        sa_relationship_kwargs={"foreign_keys": "[KB_Edge.src_node_id]"}
    )
    dst_node: KB_Node = ORMRelationship(
        sa_relationship_kwargs={"foreign_keys": "[KB_Edge.dst_node_id]"}
    )
