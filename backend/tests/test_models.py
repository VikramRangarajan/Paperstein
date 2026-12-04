"""Unit tests for ``app.models``: shared column defaults and identity entities.

The ``Literal`` type aliases carry no runtime behavior (they are erased to
strings), so the tests exercise the default helpers that back the SQLModel
entities: :func:`app.models.uuid_pk` must generate distinct valid UUID4s and
:func:`app.models.utc_now` must return timezone-aware UTC datetimes at whole-
second precision.

The identity/ownership entities (:class:`~app.models.User`,
:class:`~app.models.Team`, :class:`~app.models.Membership`) are verified at the
object and table-metadata level: constructing a SQLModel instance fires the
``default_factory`` defaults without a database, and SQLAlchemy's ``__table__``
introspection exposes the columns, foreign keys, and the unique constraint.
None of these tests open a live Postgres connection; the real persist-and-
retrieve round trip runs in CI against Postgres.
"""

from datetime import UTC, datetime
from uuid import UUID

import pytest
from pgvector.sqlalchemy import Vector
from sqlalchemy import String, Table, UniqueConstraint
from sqlalchemy import inspect as sa_inspect
from sqlalchemy.dialects.postgresql import JSONB
from sqlmodel import SQLModel
from sqlmodel.sql.sqltypes import AutoString

from app import models


def _table(name: str) -> Table:
    """Return the mapped SQLAlchemy ``Table`` for ``name`` from the metadata.

    Reading from ``SQLModel.metadata`` keeps the introspection statically typed
    (the model classes do not expose ``__table__`` to the type checker).
    """
    return SQLModel.metadata.tables[name]


def test_uuid_pk_returns_version_4_uuid() -> None:
    value = models.uuid_pk()
    assert value.version == 4


def test_uuid_pk_returns_distinct_values() -> None:
    values = {models.uuid_pk() for _ in range(1000)}
    # A fresh random UUID4 each call, so all 1000 are distinct.
    assert len(values) == 1000


def test_utc_now_is_timezone_aware_utc() -> None:
    now = models.utc_now()
    assert now.tzinfo is not None
    # Normalized to UTC regardless of how the offset is spelled.
    assert now.utcoffset() == UTC.utcoffset(None)


def test_utc_now_has_second_precision() -> None:
    now = models.utc_now()
    # Truncated to whole seconds: at least one-second precision.
    assert now.microsecond == 0


def test_utc_now_tracks_the_clock() -> None:
    before = datetime.now(UTC).replace(microsecond=0)
    now = models.utc_now()
    after = datetime.now(UTC).replace(microsecond=0)
    # The timestamp reflects the current clock, bounded by calls around it.
    assert before <= now <= after


def test_user_defaults_fire_on_construction() -> None:
    user = models.User(name="Ada", username="ada", password_hash="hashed")
    # The id/created_at defaults fire via default_factory, no database needed.
    assert user.id.version == 4
    assert user.created_at.tzinfo is not None
    assert user.created_at.microsecond == 0
    assert user.name == "Ada"
    assert user.username == "ada"


def test_user_table_columns_and_constraints() -> None:
    table = _table("user")
    assert table.name == "user"
    assert set(table.c.keys()) == {"id", "name", "username", "password_hash", "created_at"}
    assert table.c.id.primary_key
    # username is unique and indexed so a login resolves exactly one User.
    assert table.c.username.unique
    assert table.c.username.index


def test_team_defaults_fire_on_construction() -> None:
    team = models.Team(name="Reproducers")
    assert team.id.version == 4
    assert team.created_at.tzinfo is not None
    assert team.created_at.microsecond == 0
    assert team.name == "Reproducers"


def test_team_table_columns() -> None:
    table = _table("team")
    assert table.name == "team"
    assert set(table.c.keys()) == {"id", "name", "created_at"}
    assert table.c.id.primary_key


def test_membership_defaults_and_role() -> None:
    user_id = models.uuid_pk()
    team_id = models.uuid_pk()
    membership = models.Membership(user_id=user_id, team_id=team_id)
    assert membership.id.version == 4
    assert membership.user_id == user_id
    assert membership.team_id == team_id
    # Role defaults to "member" and is stored/typed as the Role Literal alias.
    assert membership.role == "member"


def test_membership_accepts_leader_role() -> None:
    membership = models.Membership(
        user_id=models.uuid_pk(), team_id=models.uuid_pk(), role="leader"
    )
    assert membership.role == "leader"


def test_membership_table_columns_and_foreign_keys() -> None:
    table = _table("membership")
    assert table.name == "membership"
    assert set(table.c.keys()) == {"id", "user_id", "team_id", "role"}
    assert table.c.id.primary_key
    # role persists as a plain string column, not an enum type.
    assert isinstance(table.c.role.type, String)
    user_fks = {fk.target_fullname for fk in table.c.user_id.foreign_keys}
    team_fks = {fk.target_fullname for fk in table.c.team_id.foreign_keys}
    assert user_fks == {"user.id"}
    assert team_fks == {"team.id"}


def test_membership_unique_user_team_constraint() -> None:
    table = _table("membership")
    unique_constraints = [
        constraint for constraint in table.constraints if isinstance(constraint, UniqueConstraint)
    ]
    # Exactly one unique constraint, over (user_id, team_id): a User joins a
    # given Team at most once.
    assert len(unique_constraints) == 1
    assert [column.name for column in unique_constraints[0].columns] == ["user_id", "team_id"]


def test_entities_use_uuid_primary_keys() -> None:
    # Every identity entity keys on a freshly generated UUID4 primary key.
    user = models.User(name="n", username="r", password_hash="h")
    team = models.Team(name="t")
    membership = models.Membership(user_id=user.id, team_id=team.id)
    for identifier in (user.id, team.id, membership.id):
        assert isinstance(identifier, UUID)
        assert identifier.version == 4
    for name in ("user", "team", "membership"):
        assert _table(name).c.id.primary_key


def test_repository_reference_defaults_and_fields() -> None:
    ref = models.Repository_Reference(
        host_url="https://github.com", owner="octocat", name="hello-world"
    )
    assert ref.id.version == 4
    assert ref.host_url == "https://github.com"
    assert ref.owner == "octocat"
    assert ref.name == "hello-world"


def test_repository_reference_table_columns() -> None:
    table = _table("repository_reference")
    assert table.name == "repository_reference"
    assert set(table.c.keys()) == {"id", "host_url", "owner", "name"}
    assert table.c.id.primary_key


def test_paper_defaults_fire_on_construction() -> None:
    paper = models.Paper(source_ref="arxiv:1234.5678")
    assert paper.id.version == 4
    assert paper.source_ref == "arxiv:1234.5678"
    # extracted_metadata defaults to an empty JSONB document, not None.
    assert paper.extracted_metadata == {}
    # The repository reference is optional: a paper may have no published code.
    assert paper.repository_reference_id is None


def test_paper_accepts_metadata_and_repository_reference() -> None:
    ref_id = models.uuid_pk()
    paper = models.Paper(
        source_ref="arxiv:1234.5678",
        extracted_metadata={"title": "A Paper", "authors": ["Ada"]},
        repository_reference_id=ref_id,
    )
    assert paper.extracted_metadata == {"title": "A Paper", "authors": ["Ada"]}
    assert paper.repository_reference_id == ref_id


def test_paper_table_columns_and_foreign_keys() -> None:
    table = _table("paper")
    assert table.name == "paper"
    assert set(table.c.keys()) == {
        "id",
        "source_ref",
        "extracted_metadata",
        "repository_reference_id",
    }
    assert table.c.id.primary_key
    # extracted_metadata is a non-null JSONB column.
    assert isinstance(table.c.extracted_metadata.type, JSONB)
    assert not table.c.extracted_metadata.nullable
    # repository_reference_id is a nullable FK to repository_reference.
    assert table.c.repository_reference_id.nullable
    ref_fks = {fk.target_fullname for fk in table.c.repository_reference_id.foreign_keys}
    assert ref_fks == {"repository_reference.id"}


def test_project_defaults_fire_on_construction() -> None:
    team_id = models.uuid_pk()
    paper_id = models.uuid_pk()
    user_id = models.uuid_pk()
    project = models.Project(
        name="Reproduce A Paper",
        team_id=team_id,
        paper_id=paper_id,
        created_by_user_id=user_id,
    )
    assert project.id.version == 4
    assert project.created_at.tzinfo is not None
    assert project.created_at.microsecond == 0
    assert project.name == "Reproduce A Paper"
    assert project.team_id == team_id
    assert project.paper_id == paper_id
    assert project.created_by_user_id == user_id
    # visibility defaults to private (Req 11.2) and status to submitted.
    assert project.visibility == "private"
    assert project.status == "submitted"
    # Optional reporting fields default to None.
    assert project.repo_url is None
    assert project.error_message is None
    assert project.rejection_reason is None
    # The metadata JSONB is exposed as project_metadata, defaulting to empty.
    assert project.project_metadata == {}


def test_project_accepts_overrides() -> None:
    project = models.Project(
        name="Reproduce A Paper",
        team_id=models.uuid_pk(),
        paper_id=models.uuid_pk(),
        created_by_user_id=models.uuid_pk(),
        visibility="public",
        status="completed",
        repo_url="https://github.com/octocat/hello-world",
        error_message="boom",
        rejection_reason="needs GPU",
        project_metadata={"notes": "n"},
    )
    assert project.visibility == "public"
    assert project.status == "completed"
    assert project.repo_url == "https://github.com/octocat/hello-world"
    assert project.error_message == "boom"
    assert project.rejection_reason == "needs GPU"
    assert project.project_metadata == {"notes": "n"}


def test_project_table_columns_and_foreign_keys() -> None:
    table = _table("project")
    assert table.name == "project"
    # The reserved metadata attribute is mapped to the metadata column.
    assert set(table.c.keys()) == {
        "id",
        "name",
        "team_id",
        "paper_id",
        "created_by_user_id",
        "visibility",
        "status",
        "repo_url",
        "error_message",
        "rejection_reason",
        "activity",
        "transcript_path",
        "metadata",
        "created_at",
    }
    assert table.c.id.primary_key
    # visibility and status persist as plain string columns, not enum types.
    assert isinstance(table.c.visibility.type, String)
    assert isinstance(table.c.status.type, String)
    # metadata is a non-null JSONB column.
    assert isinstance(table.c.metadata.type, JSONB)
    assert not table.c.metadata.nullable
    # The owning/attribution foreign keys resolve to their target tables.
    team_fks = {fk.target_fullname for fk in table.c.team_id.foreign_keys}
    paper_fks = {fk.target_fullname for fk in table.c.paper_id.foreign_keys}
    user_fks = {fk.target_fullname for fk in table.c.created_by_user_id.foreign_keys}
    assert team_fks == {"team.id"}
    assert paper_fks == {"paper.id"}
    assert user_fks == {"user.id"}
    # The required FKs are non-null; optional reporting columns are nullable.
    assert not table.c.team_id.nullable
    assert not table.c.paper_id.nullable
    assert not table.c.created_by_user_id.nullable
    assert table.c.repo_url.nullable
    assert table.c.error_message.nullable
    assert table.c.rejection_reason.nullable


def test_analysis_result_defaults_fire_on_construction() -> None:
    project_id = models.uuid_pk()
    result = models.Analysis_Result(project_id=project_id)
    assert result.id.version == 4
    assert result.project_id == project_id
    # content defaults to an empty JSONB document, not None.
    assert result.content == {}


def test_analysis_result_accepts_content() -> None:
    result = models.Analysis_Result(
        project_id=models.uuid_pk(), content={"experiments": [{"name": "exp1"}]}
    )
    assert result.content == {"experiments": [{"name": "exp1"}]}


def test_analysis_result_table_columns_and_foreign_keys() -> None:
    table = _table("analysis_result")
    assert table.name == "analysis_result"
    assert set(table.c.keys()) == {"id", "project_id", "content"}
    assert table.c.id.primary_key
    # content is a non-null JSONB column.
    assert isinstance(table.c.content.type, JSONB)
    assert not table.c.content.nullable
    project_fks = {fk.target_fullname for fk in table.c.project_id.foreign_keys}
    assert project_fks == {"project.id"}
    assert not table.c.project_id.nullable


def test_fix_record_defaults_fire_on_construction() -> None:
    project_id = models.uuid_pk()
    record = models.Fix_Record(
        project_id=project_id, category="dependencies", summary="Pinned numpy"
    )
    assert record.id.version == 4
    assert record.project_id == project_id
    assert record.category == "dependencies"
    assert record.summary == "Pinned numpy"
    assert record.created_at.tzinfo is not None
    assert record.created_at.microsecond == 0


def test_fix_record_table_columns_and_foreign_keys() -> None:
    table = _table("fix_record")
    assert table.name == "fix_record"
    assert set(table.c.keys()) == {"id", "project_id", "category", "summary", "created_at"}
    assert table.c.id.primary_key
    # category persists as a plain string column, not an enum type.
    assert isinstance(table.c.category.type, String)
    # summary is a string column capped at 500 characters.
    summary_type = table.c.summary.type
    assert isinstance(summary_type, AutoString)
    assert summary_type.length == 500
    project_fks = {fk.target_fullname for fk in table.c.project_id.foreign_keys}
    assert project_fks == {"project.id"}
    assert not table.c.project_id.nullable


def test_agent_session_defaults_fire_on_construction() -> None:
    project_id = models.uuid_pk()
    team_id = models.uuid_pk()
    user_id = models.uuid_pk()
    session = models.AgentSession(
        project_id=project_id, team_id=team_id, started_by_user_id=user_id
    )
    assert session.id.version == 4
    assert session.project_id == project_id
    assert session.team_id == team_id
    assert session.started_by_user_id == user_id
    assert session.started_at.tzinfo is not None
    assert session.started_at.microsecond == 0
    # agent_metadata defaults to an empty JSONB document, not None.
    assert session.agent_metadata == {}


def test_agent_session_accepts_metadata() -> None:
    session = models.AgentSession(
        project_id=models.uuid_pk(),
        team_id=models.uuid_pk(),
        started_by_user_id=models.uuid_pk(),
        agent_metadata={"cli_session": "abc123"},
    )
    assert session.agent_metadata == {"cli_session": "abc123"}


def test_agent_session_table_columns_and_foreign_keys() -> None:
    table = _table("agentsession")
    assert table.name == "agentsession"
    assert set(table.c.keys()) == {
        "id",
        "project_id",
        "team_id",
        "started_by_user_id",
        "started_at",
        "agent_metadata",
    }
    assert table.c.id.primary_key
    # agent_metadata is a non-null JSONB column.
    assert isinstance(table.c.agent_metadata.type, JSONB)
    assert not table.c.agent_metadata.nullable
    project_fks = {fk.target_fullname for fk in table.c.project_id.foreign_keys}
    team_fks = {fk.target_fullname for fk in table.c.team_id.foreign_keys}
    user_fks = {fk.target_fullname for fk in table.c.started_by_user_id.foreign_keys}
    assert project_fks == {"project.id"}
    assert team_fks == {"team.id"}
    assert user_fks == {"user.id"}
    assert not table.c.project_id.nullable
    assert not table.c.team_id.nullable
    assert not table.c.started_by_user_id.nullable


def test_experiment_defaults_fire_on_construction() -> None:
    project_id = models.uuid_pk()
    experiment = models.Experiment(project_id=project_id, name="Table 1", number=1)
    assert experiment.id.version == 4
    assert experiment.project_id == project_id
    assert experiment.name == "Table 1"
    assert experiment.number == 1
    # hyperparameters defaults to an empty JSONB document; config_found to False.
    assert experiment.hyperparameters == {}
    assert experiment.config_found is False


def test_experiment_accepts_overrides() -> None:
    experiment = models.Experiment(
        project_id=models.uuid_pk(),
        name="Table 2",
        number=2,
        hyperparameters={"lr": 0.01},
        config_found=True,
    )
    assert experiment.hyperparameters == {"lr": 0.01}
    assert experiment.config_found is True


def test_experiment_table_columns_and_foreign_keys() -> None:
    table = _table("experiment")
    assert table.name == "experiment"
    assert set(table.c.keys()) == {
        "id",
        "project_id",
        "name",
        "number",
        "hyperparameters",
        "config_found",
        "paper_metrics",
    }
    assert table.c.id.primary_key
    # hyperparameters and paper_metrics are non-null JSONB columns.
    assert isinstance(table.c.hyperparameters.type, JSONB)
    assert not table.c.hyperparameters.nullable
    assert isinstance(table.c.paper_metrics.type, JSONB)
    assert not table.c.paper_metrics.nullable
    project_fks = {fk.target_fullname for fk in table.c.project_id.foreign_keys}
    assert project_fks == {"project.id"}
    assert not table.c.project_id.nullable


def test_experiment_run_defaults_fire_on_construction() -> None:
    experiment_id = models.uuid_pk()
    run = models.ExperimentRun(experiment_id=experiment_id, variant="baseline")
    assert run.id.version == 4
    assert run.experiment_id == experiment_id
    assert run.variant == "baseline"
    # status defaults to queued; metrics to an empty JSONB document.
    assert run.status == "queued"
    assert run.metrics == {}
    assert run.artifact_ref is None
    # No run-spec by default: the run uses the default experiment contract.
    assert run.run_spec is None
    assert run.created_at.tzinfo is not None
    assert run.created_at.microsecond == 0
    # The run has not finished, so finished_at is None.
    assert run.finished_at is None


def test_experiment_run_accepts_overrides() -> None:
    finished = models.utc_now()
    run = models.ExperimentRun(
        experiment_id=models.uuid_pk(),
        variant="fixed",
        status="succeeded",
        metrics={"accuracy": 0.95},
        artifact_ref="s3://bucket/run.log",
        run_spec={"setup": ["pip install ."], "run": ["python main.py"], "metrics_path": "m.json"},
        finished_at=finished,
    )
    assert run.variant == "fixed"
    assert run.status == "succeeded"
    assert run.metrics == {"accuracy": 0.95}
    assert run.artifact_ref == "s3://bucket/run.log"
    assert run.run_spec == {
        "setup": ["pip install ."],
        "run": ["python main.py"],
        "metrics_path": "m.json",
    }
    assert run.finished_at == finished


def test_run_spec_defaults_and_fields() -> None:
    # A RunSpec carries only the agent-owned workload; setup defaults to empty.
    spec = models.RunSpec(run=["python main.py"], metrics_path="out/metrics.json")
    assert spec.setup == []
    assert spec.run == ["python main.py"]
    assert spec.metrics_path == "out/metrics.json"

    full = models.RunSpec(
        setup=["pip install -r requirements.txt", "python prepare.py"],
        run=["python experiment.py", "python collect.py"],
        metrics_path="results/metrics.json",
    )
    assert full.setup == ["pip install -r requirements.txt", "python prepare.py"]
    assert full.run == ["python experiment.py", "python collect.py"]
    assert full.metrics_path == "results/metrics.json"


def test_experiment_run_table_columns_and_foreign_keys() -> None:
    table = _table("experimentrun")
    assert table.name == "experimentrun"
    assert set(table.c.keys()) == {
        "id",
        "experiment_id",
        "variant",
        "status",
        "metrics",
        "artifact_ref",
        "run_spec",
        "created_at",
        "finished_at",
    }
    assert table.c.id.primary_key
    # variant and status persist as plain string columns, not enum types.
    assert isinstance(table.c.variant.type, String)
    assert isinstance(table.c.status.type, String)
    # metrics is a non-null JSONB column.
    assert isinstance(table.c.metrics.type, JSONB)
    assert not table.c.metrics.nullable
    # run_spec is a nullable JSONB column (None => default experiment contract).
    assert isinstance(table.c.run_spec.type, JSONB)
    assert table.c.run_spec.nullable
    experiment_fks = {fk.target_fullname for fk in table.c.experiment_id.foreign_keys}
    assert experiment_fks == {"experiment.id"}
    assert not table.c.experiment_id.nullable
    # Optional run fields are nullable.
    assert table.c.artifact_ref.nullable
    assert table.c.finished_at.nullable


def test_report_defaults_fire_on_construction() -> None:
    project_id = models.uuid_pk()
    report = models.Report(project_id=project_id)
    assert report.id.version == 4
    assert report.project_id == project_id
    # reproduced / not_reproduced default to empty JSONB lists.
    assert report.reproduced == []
    assert report.not_reproduced == []
    assert report.repo_url is None
    assert report.rejected_for_resources is False
    assert report.rejection_reason is None
    assert report.summary == ""
    assert report.created_at.tzinfo is not None
    assert report.created_at.microsecond == 0


def test_report_accepts_overrides() -> None:
    reproduced = [models.uuid_pk()]
    not_reproduced = [models.uuid_pk(), models.uuid_pk()]
    report = models.Report(
        project_id=models.uuid_pk(),
        reproduced=reproduced,
        not_reproduced=not_reproduced,
        repo_url="https://github.com/octocat/hello-world",
        rejected_for_resources=True,
        rejection_reason="needs GPU",
        summary="Reproduced 1 of 3 experiments.",
    )
    assert report.reproduced == reproduced
    assert report.not_reproduced == not_reproduced
    assert report.repo_url == "https://github.com/octocat/hello-world"
    assert report.rejected_for_resources is True
    assert report.rejection_reason == "needs GPU"
    assert report.summary == "Reproduced 1 of 3 experiments."


def test_report_table_columns_and_foreign_keys() -> None:
    table = _table("report")
    assert table.name == "report"
    assert set(table.c.keys()) == {
        "id",
        "project_id",
        "reproduced",
        "not_reproduced",
        "repo_url",
        "rejected_for_resources",
        "rejection_reason",
        "summary",
        "created_at",
    }
    assert table.c.id.primary_key
    # One report per project: project_id is unique.
    assert table.c.project_id.unique
    project_fks = {fk.target_fullname for fk in table.c.project_id.foreign_keys}
    assert project_fks == {"project.id"}
    assert not table.c.project_id.nullable
    # reproduced / not_reproduced are non-null JSONB columns.
    assert isinstance(table.c.reproduced.type, JSONB)
    assert not table.c.reproduced.nullable
    assert isinstance(table.c.not_reproduced.type, JSONB)
    assert not table.c.not_reproduced.nullable
    # Optional reporting fields are nullable.
    assert table.c.repo_url.nullable
    assert table.c.rejection_reason.nullable


def test_knowledge_base_defaults_fire_on_construction() -> None:
    team_id = models.uuid_pk()
    kb = models.Knowledge_Base(team_id=team_id)
    assert kb.id.version == 4
    assert kb.team_id == team_id


def test_knowledge_base_table_columns_and_constraints() -> None:
    table = _table("knowledge_base")
    assert table.name == "knowledge_base"
    assert set(table.c.keys()) == {"id", "team_id"}
    assert table.c.id.primary_key
    # One KB per team: team_id is unique and a FK to team.
    assert table.c.team_id.unique
    assert not table.c.team_id.nullable
    team_fks = {fk.target_fullname for fk in table.c.team_id.foreign_keys}
    assert team_fks == {"team.id"}


def test_kb_node_defaults_fire_on_construction() -> None:
    knowledge_base_id = models.uuid_pk()
    paper_id = models.uuid_pk()
    node = models.KB_Node(
        knowledge_base_id=knowledge_base_id,
        paper_id=paper_id,
        embedding=[0.1, 0.2, 0.3],
    )
    assert node.id.version == 4
    assert node.knowledge_base_id == knowledge_base_id
    assert node.paper_id == paper_id
    assert node.embedding == [0.1, 0.2, 0.3]


def test_kb_node_table_columns_and_foreign_keys() -> None:
    table = _table("kb_node")
    assert table.name == "kb_node"
    assert set(table.c.keys()) == {"id", "knowledge_base_id", "paper_id", "embedding"}
    assert table.c.id.primary_key
    # embedding is a non-null pgvector Vector column.
    assert isinstance(table.c.embedding.type, Vector)
    assert not table.c.embedding.nullable
    kb_fks = {fk.target_fullname for fk in table.c.knowledge_base_id.foreign_keys}
    paper_fks = {fk.target_fullname for fk in table.c.paper_id.foreign_keys}
    assert kb_fks == {"knowledge_base.id"}
    assert paper_fks == {"paper.id"}
    assert not table.c.knowledge_base_id.nullable
    assert not table.c.paper_id.nullable


def test_kb_edge_defaults_fire_on_construction() -> None:
    knowledge_base_id = models.uuid_pk()
    src_node_id = models.uuid_pk()
    dst_node_id = models.uuid_pk()
    edge = models.KB_Edge(
        knowledge_base_id=knowledge_base_id,
        src_node_id=src_node_id,
        dst_node_id=dst_node_id,
        relationship="semantic",
    )
    assert edge.id.version == 4
    assert edge.knowledge_base_id == knowledge_base_id
    assert edge.src_node_id == src_node_id
    assert edge.dst_node_id == dst_node_id
    assert edge.relationship == "semantic"
    # weight is optional and defaults to None for unscored edges.
    assert edge.weight is None


def test_kb_edge_accepts_weight_and_relationship() -> None:
    edge = models.KB_Edge(
        knowledge_base_id=models.uuid_pk(),
        src_node_id=models.uuid_pk(),
        dst_node_id=models.uuid_pk(),
        relationship="author",
        weight=0.87,
    )
    assert edge.relationship == "author"
    assert edge.weight == 0.87


def test_kb_edge_table_columns_and_foreign_keys() -> None:
    table = _table("kb_edge")
    assert table.name == "kb_edge"
    assert set(table.c.keys()) == {
        "id",
        "knowledge_base_id",
        "src_node_id",
        "dst_node_id",
        "relationship",
        "weight",
    }
    assert table.c.id.primary_key
    # relationship persists as a plain string column, not an enum type.
    assert isinstance(table.c.relationship.type, String)
    kb_fks = {fk.target_fullname for fk in table.c.knowledge_base_id.foreign_keys}
    src_fks = {fk.target_fullname for fk in table.c.src_node_id.foreign_keys}
    dst_fks = {fk.target_fullname for fk in table.c.dst_node_id.foreign_keys}
    assert kb_fks == {"knowledge_base.id"}
    assert src_fks == {"kb_node.id"}
    assert dst_fks == {"kb_node.id"}
    assert not table.c.knowledge_base_id.nullable
    assert not table.c.src_node_id.nullable
    assert not table.c.dst_node_id.nullable
    # weight is an optional numeric edge weight.
    assert table.c.weight.nullable


# Each (child model, attribute, foreign-key column) is a parent link that some
# route inserts in the same transaction as its parent. SQLAlchemy only orders a
# flush parent-first when a relationship covers the FK; without one it may
# insert the child first and Postgres rejects it (seen on POST /api/teams).
_PARENT_LINKS: list[tuple[type, str, str]] = [
    (models.Membership, "team", "team_id"),
    (models.Knowledge_Base, "team", "team_id"),
    (models.Paper, "repository_reference", "repository_reference_id"),
    (models.Project, "paper", "paper_id"),
    (models.KB_Node, "knowledge_base", "knowledge_base_id"),
    (models.KB_Node, "paper", "paper_id"),
    (models.KB_Edge, "src_node", "src_node_id"),
    (models.KB_Edge, "dst_node", "dst_node_id"),
]


@pytest.mark.parametrize(("model", "attr", "fk_column"), _PARENT_LINKS)
def test_parent_link_orders_inserts(model: type, attr: str, fk_column: str) -> None:
    relationship = sa_inspect(model).relationships[attr]
    assert relationship.direction.name == "MANYTOONE"
    assert [column.name for column in relationship.local_columns] == [fk_column]
