"""Tests for the real agent runner, its transcript streaming, and the agent prompt.

The genuinely-unreachable part of :class:`~app.pipeline.agent_runner.KiroCliAgentRunner`
— spawning the real ``kiro-cli`` subprocess and reading its live byte stream — is
not reachable in CI (no Kiro CLI/credits) and is marked ``# pragma: no cover``.
Everything *around* it is pure/testable and covered here: the argv builder, the
subprocess-env builder, the MCP-endpoint resolver, the transcript path/header/
stream helpers, the prompt renderer, and the runner's ``run`` body with the
subprocess call monkeypatched to a canned line stream so the transcript is
written and the callback fires without a real process.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from uuid import UUID, uuid4

import pytest

from app.pipeline import agent_runner
from app.pipeline.agent import AgentContext
from app.pipeline.agent_prompt import (
    PAPERSTEIN_AGENT_NAME,
    _envelope_description,
    render_agent_prompt,
)
from app.pipeline.agent_runner import (
    KIRO_CLI_BINARY,
    KiroCliAgentRunner,
    build_cli_argv,
    build_subprocess_env,
    mcp_endpoint,
)
from app.pipeline.cpu_worker import ResourceEnvelope
from app.pipeline.transcript import (
    DEFAULT_TRANSCRIPT_DIR,
    stream_lines_to_file,
    transcript_base_dir,
    transcript_path_for,
    write_transcript_header,
)


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


def _ctx() -> AgentContext:
    return AgentContext(
        project_id=UUID(int=1),
        paper_source_ref="arxiv:1234.5678",
        agent_token="tok-abc",
        mount_path="/workspace/repo",
    )


# --------------------------------------------------------------------------- #
# transcript                                                                  #
# --------------------------------------------------------------------------- #


def test_transcript_base_dir_default_and_override(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("PAPERSTEIN_TRANSCRIPT_DIR", raising=False)
    assert transcript_base_dir() == DEFAULT_TRANSCRIPT_DIR
    monkeypatch.setenv("PAPERSTEIN_TRANSCRIPT_DIR", "/tmp/custom-transcripts")
    assert transcript_base_dir() == Path("/tmp/custom-transcripts")


def test_transcript_path_for_creates_base_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    base = tmp_path / "nested" / "transcripts"
    monkeypatch.setenv("PAPERSTEIN_TRANSCRIPT_DIR", str(base))
    project_id = uuid4()
    path = transcript_path_for(project_id)
    assert path == base / f"{project_id}.md"
    assert base.is_dir()


def test_write_transcript_header_writes_a_markdown_header(tmp_path: Path) -> None:
    project_id = uuid4()
    file = tmp_path / "t.md"
    with file.open("w", encoding="utf-8") as handle:
        write_transcript_header(handle, project_id)
    text = file.read_text(encoding="utf-8")
    assert "# Paperstein agent transcript" in text
    assert str(project_id) in text
    assert "```text" in text


@pytest.mark.anyio
async def test_stream_lines_to_file_appends_each_line_with_newline(tmp_path: Path) -> None:
    file = tmp_path / "t.md"

    async def _lines() -> AsyncIterator[str]:
        yield "first line\n"  # already newline-terminated
        yield "second line"  # missing newline — the helper appends one

    with file.open("w", encoding="utf-8") as handle:
        await stream_lines_to_file(_lines(), handle)
    assert file.read_text(encoding="utf-8") == "first line\nsecond line\n"


# --------------------------------------------------------------------------- #
# agent_prompt                                                                #
# --------------------------------------------------------------------------- #


def test_envelope_description_mentions_the_fixed_numbers() -> None:
    text = _envelope_description(ResourceEnvelope(cpus=2, memory_mb=8192, wallclock_seconds=1800))
    assert "2 CPU core(s)" in text
    assert "8192 MB" in text
    assert "1800s" in text
    assert "no GPU" in text


def test_render_agent_prompt_includes_context_and_endpoint_and_envelope() -> None:
    ctx = _ctx()
    prompt = render_agent_prompt(ctx, "http://host:9000/mcp")
    # The paper, the MCP credentials/endpoint, and the tools are all present.
    assert ctx.paper_source_ref in prompt
    assert str(ctx.project_id) in prompt
    assert ctx.agent_token in prompt
    assert "http://host:9000/mcp" in prompt
    assert "write_report" in prompt
    assert ctx.mount_path in prompt
    # The fixed compute envelope (default) is described for the agent's decision.
    assert "CPU core(s)" in prompt
    # Secrets are never in the prompt text.
    assert "KIRO_API_KEY" not in prompt
    assert "GITHUB_TOKEN" not in prompt


def test_render_agent_prompt_explains_the_workspace_layout() -> None:
    ctx = _ctx()
    prompt = render_agent_prompt(ctx, "http://host:9000/mcp")
    assert f"per-project WORKSPACE: {ctx.mount_path}" in prompt
    assert "SUBDIRECTORY of the workspace" in prompt
    assert "WORKSPACE ROOT" in prompt
    assert "must first `cd <repo-subdir>`" in prompt
    assert "`metrics_path` you pass is also relative to the workspace root" in prompt


def test_render_agent_prompt_accepts_a_custom_envelope() -> None:
    prompt = render_agent_prompt(
        _ctx(), "http://x/mcp", envelope=ResourceEnvelope(wallclock_seconds=7200)
    )
    assert "7200s" in prompt


# --------------------------------------------------------------------------- #
# agent_runner helpers                                                        #
# --------------------------------------------------------------------------- #


def test_mcp_endpoint_default_and_override(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("PAPERSTEIN_MCP_ENDPOINT", raising=False)
    assert mcp_endpoint() == agent_runner.DEFAULT_MCP_ENDPOINT
    monkeypatch.setenv("PAPERSTEIN_MCP_ENDPOINT", "http://backend:8000/mcp")
    assert mcp_endpoint() == "http://backend:8000/mcp"


def test_build_cli_argv_is_headless_and_selects_the_agent() -> None:
    argv = build_cli_argv("the prompt")
    assert argv[0] == KIRO_CLI_BINARY
    assert "chat" in argv
    assert "--no-interactive" in argv
    assert "--agent" in argv
    assert PAPERSTEIN_AGENT_NAME in argv
    # The prompt is a single argv element (no shell), so nothing can inject.
    assert argv[-1] == "the prompt"


def test_build_subprocess_env_passes_credentials_through_without_mutating() -> None:
    base = {"KIRO_API_KEY": "k", "GITHUB_TOKEN": "g", "PATH": "/usr/bin"}
    env = build_subprocess_env(base)
    assert env == base
    assert env is not base  # a fresh dict, never mutating the caller's
    # Mutating the returned env does not touch the original.
    env["EXTRA"] = "1"
    assert "EXTRA" not in base


@pytest.mark.anyio
async def test_run_writes_transcript_and_records_path_with_subprocess_faked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``run`` builds the transcript, fires the callback, and returns a sentinel.

    The genuinely-unreachable subprocess exec is monkeypatched to a canned line
    stream, so the testable body (prompt render, transcript path/header, callback,
    result construction, and the stream-to-file loop) is exercised without a real
    ``kiro-cli`` process.
    """
    monkeypatch.setenv("PAPERSTEIN_TRANSCRIPT_DIR", str(tmp_path))
    monkeypatch.setenv("KIRO_API_KEY", "k")
    monkeypatch.setenv("GITHUB_TOKEN", "g")

    recorded: list[tuple[UUID, Path]] = []

    async def _record(project_id: UUID, path: Path) -> None:
        recorded.append((project_id, path))

    async def _fake_run_subprocess(
        self: KiroCliAgentRunner,
        argv: list[str],
        env: dict[str, str],
        cwd: str,
        handle: object,
    ) -> None:
        # Stand in for the real subprocess: write a couple of lines into the
        # transcript handle via the real stream helper, asserting the argv/env
        # were assembled as expected.
        assert argv[0] == KIRO_CLI_BINARY
        assert env["KIRO_API_KEY"] == "k"

        async def _lines() -> AsyncIterator[str]:
            yield "agent starting\n"
            yield "agent done\n"

        await stream_lines_to_file(_lines(), handle)  # type: ignore[arg-type]

    monkeypatch.setattr(KiroCliAgentRunner, "_run_subprocess", _fake_run_subprocess)

    runner = KiroCliAgentRunner(_record)
    ctx = _ctx()
    result = await runner.run(ctx)

    # A minimal valid AgentResult sentinel the launcher ignores.
    assert result.succeeded() is True

    # The transcript path was recorded via the callback and the file holds the
    # header plus the streamed lines.
    assert len(recorded) == 1
    recorded_project_id, recorded_path = recorded[0]
    assert recorded_project_id == ctx.project_id
    assert recorded_path == tmp_path / f"{ctx.project_id}.md"
    text = recorded_path.read_text(encoding="utf-8")
    assert "# Paperstein agent transcript" in text
    assert "agent starting" in text
    assert "agent done" in text
