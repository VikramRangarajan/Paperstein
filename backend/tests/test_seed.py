"""Tests for the dev seed data in :mod:`app.seed`.

The example data is checked for internal consistency (foreign keys, reports
agreeing with run metrics, KB contents) without a database, and the command's
control flow (idempotence, local-host guard, ``--reset``) runs against fakes.
"""

from collections import Counter
from typing import Any
from uuid import UUID

import pytest
from sqlmodel import SQLModel

from app import seed
from app.models import (
    ExperimentRun,
    KB_Edge,
    KB_Node,
    Knowledge_Base,
    Membership,
    Project,
    Report,
    User,
)
from app.pipeline.verify import DEFAULT_RTOL, reproduced


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


async def _rows() -> list[SQLModel]:
    return [row for tier in await seed.build_seed_tiers() for row in tier]


def _of[T](rows: list[SQLModel], model: type[T]) -> list[T]:
    return [row for row in rows if isinstance(row, model)]


def _table(row: SQLModel) -> Any:
    return SQLModel.metadata.tables[str(type(row).__tablename__)]


def _id(row: SQLModel) -> UUID:
    return row.model_dump()["id"]


@pytest.mark.anyio
async def test_every_foreign_key_points_at_an_earlier_tier() -> None:
    # Flushing tier by tier is only safe if no row references a row in its own
    # or a later tier.
    earlier: set[tuple[str, UUID]] = set()
    for tier in await seed.build_seed_tiers():
        for row in tier:
            for column in _table(row).columns:
                value = getattr(row, column.key, None)
                for fk in column.foreign_keys:
                    if value is not None:
                        target = (fk.column.table.name, value)
                        assert target in earlier, f"{_table(row).name}.{column.key} -> {target}"
        earlier |= {(_table(row).name, _id(row)) for row in tier}


@pytest.mark.anyio
async def test_ids_are_unique_and_stable_across_builds() -> None:
    first = [_id(row) for row in await _rows()]
    second = [_id(row) for row in await _rows()]
    assert first == second
    assert not [i for i, n in Counter(first).items() if n > 1]


@pytest.mark.anyio
async def test_projects_cover_each_kind_of_outcome() -> None:
    projects = _of(await _rows(), Project)
    assert Counter(p.status for p in projects) == {
        "completed": 2,
        "rejected": 1,
        "failed": 1,
        "running": 1,
        "submitted": 1,
    }
    assert {p.visibility for p in projects} == {"public", "private"}
    by_status = {p.status: p for p in projects}
    assert by_status["failed"].error_message
    assert by_status["rejected"].rejection_reason
    assert by_status["running"].project_metadata["agent_token"] == "dev-agent-token-bert"


@pytest.mark.anyio
async def test_example_projects_are_labelled_and_link_no_invented_repos() -> None:
    rows = await _rows()
    for project in _of(rows, Project):
        assert project.name.endswith(seed.EXAMPLE_SUFFIX)
        # No agent produced a cleaned repository, so none is claimed.
        assert project.repo_url is None
    for report in _of(rows, Report):
        assert report.repo_url is None


@pytest.mark.anyio
async def test_creators_are_members_of_the_owning_team() -> None:
    rows = await _rows()
    memberships = {(m.user_id, m.team_id) for m in _of(rows, Membership)}
    for project in _of(rows, Project):
        assert (project.created_by_user_id, project.team_id) in memberships


@pytest.mark.anyio
async def test_reports_agree_with_run_metrics() -> None:
    rows = await _rows()
    runs: dict[tuple[UUID, str], ExperimentRun] = {
        (r.experiment_id, r.variant): r for r in _of(rows, ExperimentRun)
    }
    projects = {p.id: p for p in _of(rows, Project)}
    reports = _of(rows, Report)
    # Every terminal project has exactly one report; others have none.
    assert sorted(str(r.project_id) for r in reports) == sorted(
        str(p.id) for p in projects.values() if p.status in ("completed", "failed", "rejected")
    )
    for report in reports:
        for experiment_id in report.reproduced + report.not_reproduced:
            fixed = runs[(experiment_id, "fixed")].metrics
            baseline = runs[(experiment_id, "baseline")].metrics
            expected = experiment_id in report.reproduced
            assert reproduced(fixed, baseline, DEFAULT_RTOL) is expected
        project = projects[report.project_id]
        assert report.rejected_for_resources is (project.status == "rejected")
        assert report.repo_url == project.repo_url
    attention = next(r for r in reports if r.project_id == seed.seed_id("project:attention"))
    assert (len(attention.reproduced), len(attention.not_reproduced)) == (1, 1)


@pytest.mark.anyio
async def test_knowledge_bases_hold_each_teams_papers_plus_extras() -> None:
    rows = await _rows()
    kb_team = {kb.id: kb.team_id for kb in _of(rows, Knowledge_Base)}
    held = {(kb_team[n.knowledge_base_id], n.paper_id) for n in _of(rows, KB_Node)}
    # Like a real submission, every project's paper is in its own team's KB.
    for project in _of(rows, Project):
        assert (project.team_id, project.paper_id) in held
    # The public Attention paper is in both KBs, so it ranks first in the feed.
    attention_paper = seed.seed_id("paper:attention")
    assert {team for team, paper in held if paper == attention_paper} == set(kb_team.values())
    assert (seed.seed_id("team:nlp"), seed.seed_id("paper:seq2seq")) in held


@pytest.mark.anyio
async def test_edges_stay_within_one_knowledge_base() -> None:
    rows = await _rows()
    node_kb = {n.id: n.knowledge_base_id for n in _of(rows, KB_Node)}
    edges = _of(rows, KB_Edge)
    assert edges
    for edge in edges:
        assert node_kb[edge.src_node_id] == node_kb[edge.dst_node_id] == edge.knowledge_base_id


class _FakeSession:
    def __init__(self, existing: User | None) -> None:
        self.existing = existing
        self.calls: list[tuple[str, int]] = []

    async def get(self, model: type, key: UUID) -> User | None:
        assert (model, key) == (User, seed.seed_id("user:alice"))
        return self.existing

    def add_all(self, rows: list[SQLModel]) -> None:
        self.calls.append(("add_all", len(rows)))

    async def flush(self) -> None:
        self.calls.append(("flush", 0))

    async def commit(self) -> None:
        self.calls.append(("commit", 0))


@pytest.mark.anyio
async def test_seed_flushes_each_tier_then_commits_once() -> None:
    session = _FakeSession(existing=None)
    assert await seed.seed(session) is True  # type: ignore[arg-type]
    sizes = [len(tier) for tier in await seed.build_seed_tiers()]
    expected: list[tuple[str, int]] = []
    for size in sizes:
        expected += [("add_all", size), ("flush", 0)]
    assert session.calls == [*expected, ("commit", 0)]


@pytest.mark.anyio
async def test_seed_is_a_no_op_when_already_seeded() -> None:
    session = _FakeSession(existing=User(name="Alice Chen", username="alice", password_hash="h"))
    assert await seed.seed(session) is False  # type: ignore[arg-type]
    assert session.calls == []


@pytest.mark.parametrize("host", ["db", "localhost", "127.0.0.1"])
def test_local_hosts_are_allowed(host: str) -> None:
    seed.require_local_database(f"postgresql://u:p@{host}:5432/paperstein")


def test_hosted_database_is_refused() -> None:
    with pytest.raises(RuntimeError, match="Refusing to seed database host 'ep-x.neon.tech'"):
        seed.require_local_database("postgresql://u:p@ep-x.neon.tech/paperstein")


class _FakeConn:
    def __init__(self) -> None:
        self.synced: list[object] = []

    async def run_sync(self, fn: object) -> None:
        self.synced.append(fn)


class _FakeBegin:
    def __init__(self, conn: _FakeConn) -> None:
        self.conn = conn

    async def __aenter__(self) -> _FakeConn:
        return self.conn

    async def __aexit__(self, *exc: object) -> None:
        return None


class _FakeEngine:
    def __init__(self) -> None:
        self.conn = _FakeConn()
        self.disposed = False

    def begin(self) -> _FakeBegin:
        return _FakeBegin(self.conn)

    async def dispose(self) -> None:
        self.disposed = True


@pytest.mark.anyio
async def test_drop_tables_drops_all_metadata() -> None:
    engine = _FakeEngine()
    await seed.drop_tables(engine)  # type: ignore[arg-type]
    assert engine.conn.synced == [SQLModel.metadata.drop_all]


class _SessionContext:
    async def __aenter__(self) -> str:
        return "session"

    async def __aexit__(self, *exc: object) -> None:
        return None


def _patch_run(monkeypatch: pytest.MonkeyPatch, *, inserted: bool) -> tuple[_FakeEngine, list[str]]:
    monkeypatch.setenv("DATABASE_URL", "postgresql://u:p@db:5432/paperstein")
    engine = _FakeEngine()
    calls: list[str] = []

    async def _drop(eng: object) -> None:
        assert eng is engine
        calls.append("drop")

    async def _create() -> None:
        calls.append("create")

    async def _seed(session: object) -> bool:
        assert session == "session"
        calls.append("seed")
        return inserted

    monkeypatch.setattr(seed, "create_engine", lambda: engine)
    monkeypatch.setattr(seed, "drop_tables", _drop)
    monkeypatch.setattr(seed, "create_tables", _create)
    monkeypatch.setattr(seed, "create_session_factory", lambda eng: lambda: _SessionContext())
    monkeypatch.setattr(seed, "seed", _seed)
    return engine, calls


@pytest.mark.anyio
async def test_run_seeds_without_dropping(monkeypatch: pytest.MonkeyPatch) -> None:
    engine, calls = _patch_run(monkeypatch, inserted=True)
    message = await seed.run(reset=False)
    assert calls == ["create", "seed"]
    assert engine.disposed
    assert message == (
        "Seeded example data. Log in with username one of: alice, bob, carol, dave "
        "(password: paperstein)."
    )


@pytest.mark.anyio
async def test_run_reset_drops_first(monkeypatch: pytest.MonkeyPatch) -> None:
    _, calls = _patch_run(monkeypatch, inserted=True)
    await seed.run(reset=True)
    assert calls == ["drop", "create", "seed"]


@pytest.mark.anyio
async def test_run_reports_already_seeded(monkeypatch: pytest.MonkeyPatch) -> None:
    _, _ = _patch_run(monkeypatch, inserted=False)
    message = await seed.run(reset=False)
    assert message.startswith("Example data is already present")


@pytest.mark.anyio
async def test_run_refuses_hosted_database_before_connecting(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, calls = _patch_run(monkeypatch, inserted=True)
    monkeypatch.setenv("DATABASE_URL", "postgresql://u:p@prod.example.com/paperstein")
    with pytest.raises(RuntimeError, match="Refusing to seed"):
        await seed.run(reset=True)
    assert calls == []


@pytest.mark.parametrize(("argv", "reset"), [([], False), (["--reset"], True)])
def test_main_passes_reset_flag_and_prints(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    argv: list[str],
    reset: bool,
) -> None:
    async def _run(*, reset: bool) -> str:
        return f"reset={reset}"

    monkeypatch.setattr(seed, "run", _run)
    seed.main(argv)
    assert capsys.readouterr().out == f"reset={reset}\n"
