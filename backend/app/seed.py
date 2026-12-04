"""Example data for manual testing on a local development database.

Everything this module writes is invented: the projects, fixes, experiments
and metrics are illustrative, not real reproductions. Every seeded Project name
ends in :data:`EXAMPLE_SUFFIX`, and seeded Projects have no cleaned-repository
URL (``repo_url``), because no agent ever produced one; their source repository
links point at the real upstream repositories.

Run it inside the Compose stack::

    docker compose exec backend python -m app.seed          # add the example data
    docker compose exec backend python -m app.seed --reset  # wipe every table first

Rows are written directly through the ORM, not the HTTP API, so seeding never
launches the pipeline. Projects in a non-terminal status therefore stay where
they are, which is what you want when poking at the API by hand.

Seeding is idempotent: every row has a fixed id, and a second run is a no-op
while the seed users exist. It refuses to run unless ``DATABASE_URL`` points at
a local host, so it cannot write example data into a hosted database.

Log in as any user in :data:`SEED_USERS` (by username) with the password
:data:`SEED_PASSWORD`.
"""

import argparse
import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid5

from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession
from sqlmodel import SQLModel

from app.db import create_engine, create_session_factory, create_tables, get_database_url
from app.embeddings import HashingEmbeddingService, SemanticEdgeBuilder
from app.models import (
    AgentSession,
    Analysis_Result,
    Experiment,
    ExperimentRun,
    Fix_Record,
    FixCategory,
    KB_Edge,
    KB_Node,
    Knowledge_Base,
    Membership,
    Paper,
    Project,
    ProjectStatus,
    Report,
    Repository_Reference,
    Role,
    Team,
    User,
    Visibility,
)
from app.pipeline.verify import DEFAULT_RTOL, reproduced
from app.security import hash_password

_NAMESPACE = UUID("6b1f3c9e-2d4a-4f8e-9c1b-7a5e0d3f2b18")
_BASE_TIME = datetime(2026, 10, 1, 12, 0, tzinfo=UTC)

LOCAL_HOSTS: frozenset[str] = frozenset({"db", "localhost", "127.0.0.1", "::1"})
"""Hosts the seed will write to: the Compose ``db`` service and loopback."""

SEED_USERS: dict[str, str] = {
    "alice": "Alice Chen",
    "bob": "Bob Okafor",
    "carol": "Carol Diaz",
    "dave": "Dave Kim",
}
"""``username`` -> display name. Dave belongs to no team (handy for 403s)."""

SEED_PASSWORD = "paperstein"
"""The password every seeded user logs in with (demo only, never for real use)."""

EXAMPLE_SUFFIX = "(example data)"
"""Appended to every seeded Project name: their fixes and metrics are invented."""

_TEAMS: dict[str, str] = {"vision": "Vision Lab", "nlp": "NLP Group"}

_MEMBERSHIPS: list[tuple[str, str, Role]] = [
    ("alice", "vision", "leader"),
    ("bob", "vision", "member"),
    ("carol", "nlp", "leader"),
    # Alice is in both teams with a different role in each.
    ("alice", "nlp", "member"),
]


def seed_id(name: str) -> UUID:
    """Return the fixed id for a seed row, so reruns produce the same ids."""
    return uuid5(_NAMESPACE, name)


def _at(days: int) -> datetime:
    return _BASE_TIME + timedelta(days=days)


class _Tiers:
    """Collects seed rows into insert tiers.

    Rows in a later tier only reference rows in earlier tiers, so flushing tier
    by tier never violates a foreign key, whatever order SQLAlchemy picks within
    a tier.
    """

    def __init__(self) -> None:
        self.parents: list[SQLModel] = []  # users, teams, repository refs
        self.owned: list[SQLModel] = []  # memberships, knowledge bases, papers
        self.projects: list[SQLModel] = []  # projects, KB nodes
        self.details: list[SQLModel] = []  # analysis, fixes, sessions, experiments, ...
        self.runs: list[SQLModel] = []  # experiment runs

    def as_list(self) -> list[list[SQLModel]]:
        return [self.parents, self.owned, self.projects, self.details, self.runs]


def _project(
    tiers: _Tiers,
    *,
    key: str,
    title: str,
    arxiv: str,
    repo: tuple[str, str] | None,
    team: str,
    user: str,
    status: ProjectStatus,
    visibility: Visibility,
    day: int,
    **fields: Any,
) -> Project:
    """Add a Paper (with its optional repository) and its Project."""
    repository_id: UUID | None = None
    if repo is not None:
        owner, name = repo
        repository_id = seed_id(f"repo:{key}")
        tiers.parents.append(
            Repository_Reference(
                id=repository_id,
                host_url=f"https://github.com/{owner}/{name}",
                owner=owner,
                name=name,
            )
        )
    tiers.owned.append(
        Paper(
            id=seed_id(f"paper:{key}"),
            source_ref=f"{title} (arXiv:{arxiv})",
            extracted_metadata={"title": title, "arxiv_id": arxiv},
            repository_reference_id=repository_id,
        )
    )
    project = Project(
        id=seed_id(f"project:{key}"),
        # Seed projects are made up, so label them as such wherever they show.
        name=f"{title} {EXAMPLE_SUFFIX}",
        team_id=seed_id(f"team:{team}"),
        paper_id=seed_id(f"paper:{key}"),
        created_by_user_id=seed_id(f"user:{user}"),
        status=status,
        visibility=visibility,
        created_at=_at(day),
        **fields,
    )
    tiers.projects.append(project)
    return project


def _started(
    tiers: _Tiers, project: Project, user: str, analysis: dict[str, Any], day: int
) -> None:
    """Add the AgentSession and Analysis_Result of a project the agent has run on."""
    tiers.details.append(
        AgentSession(
            id=seed_id(f"session:{project.id}"),
            project_id=project.id,
            team_id=project.team_id,
            started_by_user_id=seed_id(f"user:{user}"),
            started_at=_at(day),
            agent_metadata={"mount_path": "/workspace", "seeded": True},
        )
    )
    tiers.details.append(
        Analysis_Result(
            id=seed_id(f"analysis:{project.id}"), project_id=project.id, content=analysis
        )
    )


def _fixes(tiers: _Tiers, project: Project, fixes: list[tuple[FixCategory, str]]) -> None:
    for index, (category, summary) in enumerate(fixes):
        tiers.details.append(
            Fix_Record(
                id=seed_id(f"fix:{project.id}:{index}"),
                project_id=project.id,
                category=category,
                summary=summary,
            )
        )


def _experiment(
    tiers: _Tiers,
    project: Project,
    *,
    number: int,
    name: str,
    hyperparameters: dict[str, Any],
    baseline: dict[str, float] | None,
    fixed: dict[str, float] | None = None,
) -> tuple[UUID, bool | None]:
    """Add an Experiment and its finished runs.

    Returns the experiment id and whether it reproduced (``None`` when there is
    no fixed run to compare yet).
    """
    experiment_id = seed_id(f"experiment:{project.id}:{number}")
    tiers.details.append(
        Experiment(
            id=experiment_id,
            project_id=project.id,
            name=name,
            number=number,
            hyperparameters=hyperparameters,
            config_found=baseline is not None,
        )
    )
    for variant, metrics in (("baseline", baseline), ("fixed", fixed)):
        if metrics is None:
            continue
        tiers.runs.append(
            ExperimentRun(
                id=seed_id(f"run:{experiment_id}:{variant}"),
                experiment_id=experiment_id,
                variant=variant,
                status="succeeded",
                metrics=metrics,
                artifact_ref=f"seed://{experiment_id}/{variant}/stdout.log",
                created_at=project.created_at + timedelta(hours=number),
                finished_at=project.created_at + timedelta(hours=number + 1),
            )
        )
    if baseline is None or fixed is None:
        return experiment_id, None
    return experiment_id, reproduced(fixed, baseline, DEFAULT_RTOL)


def _report(
    tiers: _Tiers,
    project: Project,
    outcomes: list[tuple[UUID, bool | None]],
    summary: str,
) -> None:
    tiers.details.append(
        Report(
            id=seed_id(f"report:{project.id}"),
            project_id=project.id,
            reproduced=[eid for eid, ok in outcomes if ok is True],
            not_reproduced=[eid for eid, ok in outcomes if ok is False],
            repo_url=project.repo_url,
            rejected_for_resources=project.status == "rejected",
            rejection_reason=project.rejection_reason,
            summary=summary,
        )
    )


def _add_projects(tiers: _Tiers) -> None:
    """One project per interesting status, across both teams."""
    # Completed, public: one experiment reproduces, one misses the 2% tolerance.
    attention = _project(
        tiers,
        key="attention",
        title="Attention Is All You Need",
        arxiv="1706.03762",
        repo=("tensorflow", "tensor2tensor"),
        team="nlp",
        user="carol",
        status="completed",
        visibility="public",
        day=0,
    )
    _started(
        tiers,
        attention,
        "carol",
        {"task": "machine translation", "framework": "tensorflow", "datasets": ["WMT14"]},
        day=0,
    )
    _fixes(
        tiers,
        attention,
        [
            ("dependencies", "Pinned tensorflow and tensor2tensor in a locked requirements file."),
            ("entry_point", "Added train.py wrapping t2t-trainer with the paper's base config."),
            ("documentation", "Rewrote the README with install, train, and evaluate steps."),
        ],
    )
    attention_outcomes = [
        _experiment(
            tiers,
            attention,
            number=1,
            name="WMT14 EN-DE, base model",
            hyperparameters={"d_model": 512, "layers": 6, "heads": 8},
            baseline={"bleu": 27.3},
            fixed={"bleu": 27.1},
        ),
        _experiment(
            tiers,
            attention,
            number=2,
            name="WMT14 EN-FR, base model",
            hyperparameters={"d_model": 512, "layers": 6, "heads": 8},
            baseline={"bleu": 38.1},
            fixed={"bleu": 36.2},
        ),
    ]
    _report(tiers, attention, attention_outcomes, "1 of 2 experiment(s) reproduced.")

    # Completed, public: everything reproduces.
    resnet = _project(
        tiers,
        key="resnet",
        title="Deep Residual Learning for Image Recognition",
        arxiv="1512.03385",
        repo=("KaimingHe", "deep-residual-networks"),
        team="vision",
        user="alice",
        status="completed",
        visibility="public",
        day=1,
    )
    _started(
        tiers,
        resnet,
        "alice",
        {"task": "image classification", "framework": "caffe", "datasets": ["CIFAR-10"]},
        day=1,
    )
    _fixes(
        tiers,
        resnet,
        [
            ("structure", "Ported the Caffe prototxt models to a PyTorch package."),
            ("reproducibility", "Fixed random seeds and logged the exact data split."),
        ],
    )
    resnet_outcomes = [
        _experiment(
            tiers,
            resnet,
            number=1,
            name="CIFAR-10, ResNet-20",
            hyperparameters={"depth": 20, "epochs": 164, "lr": 0.1},
            baseline={"top1_error": 8.75},
            fixed={"top1_error": 8.70},
        ),
        _experiment(
            tiers,
            resnet,
            number=2,
            name="CIFAR-10, ResNet-56",
            hyperparameters={"depth": 56, "epochs": 164, "lr": 0.1},
            baseline={"top1_error": 6.97},
            fixed={"top1_error": 6.99},
        ),
    ]
    _report(tiers, resnet, resnet_outcomes, "2 of 2 experiment(s) reproduced.")

    # Rejected: the training run needs hardware the workers do not have.
    ddpm = _project(
        tiers,
        key="ddpm",
        title="Denoising Diffusion Probabilistic Models",
        arxiv="2006.11239",
        repo=("hojonathanho", "diffusion"),
        team="vision",
        user="bob",
        status="rejected",
        visibility="private",
        day=2,
        rejection_reason=(
            "Training the CIFAR-10 model takes about 10.6 hours on a TPU v3-8; "
            "no GPU or TPU workers are available."
        ),
    )
    _started(
        tiers,
        ddpm,
        "bob",
        {"task": "image generation", "framework": "tensorflow", "accelerator": "tpu"},
        day=2,
    )
    _report(tiers, ddpm, [], "Rejected for lack of compute; no experiments were run.")

    # Failed: setup broke before any experiment ran.
    nerf = _project(
        tiers,
        key="nerf",
        title="NeRF: Representing Scenes as Neural Radiance Fields for View Synthesis",
        arxiv="2003.08934",
        repo=("bmild", "nerf"),
        team="vision",
        user="alice",
        status="failed",
        visibility="private",
        day=3,
        error_message=(
            "Dependency install failed: the repository pins tensorflow-gpu==1.15, "
            "which has no wheel for this Python version."
        ),
    )
    _started(tiers, nerf, "alice", {"task": "view synthesis", "framework": "tensorflow"}, day=3)
    _report(tiers, nerf, [], "Project failed: 0 of 0 experiment(s) reproduced.")

    # In progress: the agent is running on it (the single active state), baselines
    # have run and fixes are underway, nothing verified yet.
    # Its agent token lets you try POST /api/internal/experiments by hand.
    bert = _project(
        tiers,
        key="bert",
        title="BERT: Pre-training of Deep Bidirectional Transformers",
        arxiv="1810.04805",
        repo=("google-research", "bert"),
        team="nlp",
        user="alice",
        status="running",
        visibility="private",
        day=4,
        project_metadata={"agent_token": "dev-agent-token-bert"},
        activity="running baseline for GLUE MRPC fine-tuning",
    )
    _started(
        tiers,
        bert,
        "alice",
        {"task": "language understanding", "framework": "tensorflow", "datasets": ["GLUE"]},
        day=4,
    )
    _fixes(tiers, bert, [("dependencies", "Replaced tensorflow 1.x pins with a working set.")])
    _experiment(
        tiers,
        bert,
        number=1,
        name="GLUE MRPC fine-tuning, BERT-base",
        hyperparameters={"lr": 2e-5, "epochs": 3, "batch_size": 32},
        baseline={"f1": 88.9, "accuracy": 84.8},
    )
    _experiment(
        tiers,
        bert,
        number=2,
        name="SQuAD v1.1 fine-tuning, BERT-base",
        hyperparameters={"lr": 3e-5, "epochs": 2, "batch_size": 32},
        baseline=None,
    )

    # Just submitted, no repository linked.
    _project(
        tiers,
        key="adam",
        title="Adam: A Method for Stochastic Optimization",
        arxiv="1412.6980",
        repo=None,
        team="nlp",
        user="carol",
        status="submitted",
        visibility="private",
        day=5,
    )


async def _add_knowledge_bases(tiers: _Tiers) -> None:
    """Fill each team's KB the way the app does: its own papers, plus extras.

    Vision Lab also adds the public Attention paper (so it ranks first in the
    feed with two teams), and NLP Group adds a paper that has no project.
    """
    tiers.owned.append(
        Paper(
            id=seed_id("paper:seq2seq"),
            source_ref="Sequence to Sequence Learning with Neural Networks (arXiv:1409.3215)",
            extracted_metadata={
                "title": "Sequence to Sequence Learning with Neural Networks",
                "arxiv_id": "1409.3215",
            },
        )
    )
    kb_papers = {
        "vision": ["resnet", "ddpm", "nerf", "attention"],
        "nlp": ["attention", "bert", "adam", "seq2seq"],
    }
    papers = {p.id: p for p in tiers.owned if isinstance(p, Paper)}
    embedder = HashingEmbeddingService()
    edge_builder = SemanticEdgeBuilder()
    for team, keys in kb_papers.items():
        kb_id = seed_id(f"kb:{team}")
        tiers.owned.append(Knowledge_Base(id=kb_id, team_id=seed_id(f"team:{team}")))
        nodes: list[KB_Node] = []
        for key in keys:
            paper = papers[seed_id(f"paper:{key}")]
            node = KB_Node(
                id=seed_id(f"node:{team}:{key}"),
                knowledge_base_id=kb_id,
                paper_id=paper.id,
                embedding=await embedder.embed(paper.source_ref),
            )
            edges: list[KB_Edge] = await edge_builder.candidate_edges(node, nodes)
            for index, edge in enumerate(edges):
                edge.id = seed_id(f"edge:{node.id}:{index}")
            tiers.details.extend(edges)
            tiers.projects.append(node)
            nodes.append(node)


async def build_seed_tiers() -> list[list[SQLModel]]:
    """Return every seed row, grouped into foreign-key-safe insert tiers."""
    tiers = _Tiers()
    password_hash = hash_password(SEED_PASSWORD)
    for username, name in SEED_USERS.items():
        tiers.parents.append(
            User(
                id=seed_id(f"user:{username}"),
                name=name,
                username=username,
                password_hash=password_hash,
                created_at=_BASE_TIME,
            )
        )
    for key, name in _TEAMS.items():
        tiers.parents.append(Team(id=seed_id(f"team:{key}"), name=name, created_at=_BASE_TIME))
    for user, team, role in _MEMBERSHIPS:
        tiers.owned.append(
            Membership(
                id=seed_id(f"membership:{user}:{team}"),
                user_id=seed_id(f"user:{user}"),
                team_id=seed_id(f"team:{team}"),
                role=role,
            )
        )
    _add_projects(tiers)
    await _add_knowledge_bases(tiers)
    return tiers.as_list()


async def seed(session: AsyncSession) -> bool:
    """Insert the example data unless it is already there.

    Returns ``True`` when rows were inserted, ``False`` when the seed users
    already exist. Everything commits in one transaction.
    """
    if await session.get(User, seed_id("user:alice")) is not None:
        return False
    for tier in await build_seed_tiers():
        session.add_all(tier)
        await session.flush()
    await session.commit()
    return True


def require_local_database(url: str) -> None:
    """Refuse to touch any database that is not on a local host.

    Raises:
        RuntimeError: when the ``DATABASE_URL`` host is not in :data:`LOCAL_HOSTS`.
    """
    host = make_url(url).host
    if host not in LOCAL_HOSTS:
        raise RuntimeError(
            f"Refusing to seed database host {host!r}: the seed only writes to a local "
            f"database ({', '.join(sorted(LOCAL_HOSTS))})."
        )


async def drop_tables(engine: AsyncEngine) -> None:
    """Drop every application table (all data in them is lost)."""
    async with engine.begin() as conn:
        await conn.run_sync(SQLModel.metadata.drop_all)


async def run(*, reset: bool) -> str:
    """Seed the database at ``DATABASE_URL``; return a message for the console."""
    require_local_database(get_database_url())
    engine = create_engine()
    try:
        if reset:
            await drop_tables(engine)
        await create_tables()
        async with create_session_factory(engine)() as session:
            inserted = await seed(session)
    finally:
        await engine.dispose()
    if not inserted:
        return "Example data is already present; nothing to do. Use --reset to start over."
    refs = ", ".join(SEED_USERS)
    return f"Seeded example data. Log in with username one of: {refs} (password: {SEED_PASSWORD})."


def main(argv: list[str] | None = None) -> None:
    """Command-line entry point for ``python -m app.seed``."""
    parser = argparse.ArgumentParser(
        prog="python -m app.seed",
        description="Load example users, teams, and projects into a local dev database.",
    )
    parser.add_argument(
        "--reset",
        action="store_true",
        help="drop and recreate every table first (deletes ALL data, not just seed data)",
    )
    args = parser.parse_args(argv)
    print(asyncio.run(run(reset=args.reset)))


if __name__ == "__main__":  # pragma: no cover - thin shim over main(), which is tested
    main()
