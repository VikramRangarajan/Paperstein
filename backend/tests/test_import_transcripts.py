"""Tests for the ``python -m app.import_transcripts`` operator command (DB-free)."""

from __future__ import annotations

from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest

from app import import_transcripts as it
from app.models import Project, Project_Transcript
from tests.fake_session import FakeResult


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


def _project(transcript_path: str | None) -> Project:
    return Project(
        id=uuid4(),
        name="p",
        team_id=uuid4(),
        paper_id=uuid4(),
        created_by_user_id=uuid4(),
        transcript_path=transcript_path,
    )


class _Session:
    def __init__(self, projects: list[Project], stored: list[Project_Transcript]) -> None:
        self.projects = projects
        self.stored = {t.project_id: t for t in stored}
        self.committed = False

    async def __aenter__(self) -> _Session:
        return self

    async def __aexit__(self, *exc: object) -> None:
        return None

    async def execute(self, statement: Any) -> FakeResult:
        assert statement.column_descriptions[0]["entity"] is Project
        return FakeResult(list(self.projects))

    async def get(self, model: type, key: UUID) -> Project_Transcript | None:
        assert model is Project_Transcript
        return self.stored.get(key)

    def add(self, obj: Project_Transcript) -> None:
        self.stored[obj.project_id] = obj

    async def commit(self) -> None:
        self.committed = True


@pytest.mark.anyio
async def test_stores_files_resolving_relative_paths_and_reports_missing(tmp_path: Path) -> None:
    (tmp_path / "transcripts").mkdir()
    (tmp_path / "transcripts" / "a.md").write_bytes(b"hello \xff")
    absolute = tmp_path / "b.md"
    absolute.write_text("absolute", encoding="utf-8")
    relative, absolute_p, gone, none = (
        _project("transcripts/a.md"),
        _project(str(absolute)),
        _project("transcripts/gone.md"),
        _project(None),
    )
    session = _Session([relative, absolute_p, gone, none], [])

    stored, missing = await it.import_transcripts(session, tmp_path)  # type: ignore[arg-type]

    assert (stored, missing) == (2, ["transcripts/gone.md"])
    assert session.stored[relative.id].content == "hello \ufffd"
    assert session.stored[absolute_p.id].content == "absolute"
    assert session.committed


@pytest.mark.anyio
async def test_rerun_replaces_the_stored_copy(tmp_path: Path) -> None:
    (tmp_path / "t.md").write_text("new", encoding="utf-8")
    project = _project("t.md")
    old = Project_Transcript(project_id=project.id, content="old")
    before = old.updated_at
    session = _Session([project], [old])

    assert await it.import_transcripts(session, tmp_path) == (1, [])  # type: ignore[arg-type]
    assert session.stored[project.id] is old
    assert old.content == "new"
    assert old.updated_at >= before


def test_main_runs_and_prints_a_summary(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    calls: dict[str, Any] = {}
    disposed: list[bool] = []

    class _Engine:
        async def dispose(self) -> None:
            disposed.append(True)

    async def _create() -> None:
        calls["tables"] = True

    async def _import(session: object, base: Path) -> tuple[int, list[str]]:
        calls["base"] = base
        return 3, ["x.md"]

    monkeypatch.setattr(it, "create_tables", _create)
    monkeypatch.setattr(it, "create_engine", _Engine)
    monkeypatch.setattr(it, "create_session_factory", lambda engine: lambda: _Session([], []))
    monkeypatch.setattr(it, "import_transcripts", _import)

    it.main(["--base", str(tmp_path)])

    assert calls == {"tables": True, "base": tmp_path}
    assert disposed == [True]
    assert capsys.readouterr().out == "Stored 3 transcript(s).\nMissing file: x.md\n"
