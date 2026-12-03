"""Tests for the per-project workspace helper (:mod:`app.pipeline.workspace`)."""

from __future__ import annotations

from pathlib import Path
from uuid import uuid4

import pytest

from app.pipeline import workspace
from app.pipeline.workspace import (
    AgentDefinitionError,
    agent_definition_source,
    provision_workspace,
    workspace_base,
    workspace_path_for,
)


def test_path_is_absolute_and_built_from_base_and_uuid_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PAPERSTEIN_WORKSPACE_DIR", str(tmp_path))
    project_id = uuid4()
    path = workspace_path_for(project_id)
    assert path.is_absolute()
    assert path == tmp_path.resolve() / str(project_id)
    assert path.parent == workspace_base()


def test_default_base_is_workspaces_under_the_cwd(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("PAPERSTEIN_WORKSPACE_DIR")
    monkeypatch.chdir(tmp_path)
    assert workspace_base() == (tmp_path / "workspaces").resolve()


def test_default_agent_definition_is_the_repo_root_one() -> None:
    assert agent_definition_source().is_file()
    assert agent_definition_source().parts[-3:] == (".kiro", "agents", "paperstein.json")


def test_agent_definition_env_override(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PAPERSTEIN_AGENT_DEF", str(tmp_path / "x.json"))
    assert agent_definition_source() == tmp_path / "x.json"


def test_provision_copies_the_definition_and_is_idempotent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = tmp_path / "src.json"
    source.write_text('{"name": "paperstein"}', encoding="utf-8")
    monkeypatch.setenv("PAPERSTEIN_AGENT_DEF", str(source))
    project_id = uuid4()
    for _ in range(2):
        result = provision_workspace(project_id)
    assert result == workspace_path_for(project_id)
    copied = result / ".kiro" / "agents" / "paperstein.json"
    assert copied.read_text(encoding="utf-8") == '{"name": "paperstein"}'


def test_provision_fails_clearly_when_the_definition_is_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PAPERSTEIN_AGENT_DEF", str(tmp_path / "missing.json"))
    with pytest.raises(AgentDefinitionError, match="not found"):
        provision_workspace(uuid4())


def test_provision_wraps_filesystem_errors(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    source = tmp_path / "src.json"
    source.write_text("{}", encoding="utf-8")
    monkeypatch.setenv("PAPERSTEIN_AGENT_DEF", str(source))
    blocker = tmp_path / "blocker"
    blocker.write_text("a file, not a directory", encoding="utf-8")
    monkeypatch.setenv("PAPERSTEIN_WORKSPACE_DIR", str(blocker))
    with pytest.raises(AgentDefinitionError, match="Could not prepare"):
        provision_workspace(uuid4())


def test_module_constants_name_the_env_vars() -> None:
    assert workspace.WORKSPACE_DIR_ENV == "PAPERSTEIN_WORKSPACE_DIR"
    assert workspace.AGENT_DEF_ENV == "PAPERSTEIN_AGENT_DEF"
