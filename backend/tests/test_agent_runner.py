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
    ComputeTarget,
    _compute_description,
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


def test_compute_description_subprocess_cpu_only() -> None:
    text = _compute_description(
        ComputeTarget(envelope=ResourceEnvelope(cpus=2, memory_mb=8192, wallclock_seconds=1800))
    )
    assert "2 CPU core(s)" in text
    assert "8192 MB" in text
    assert "1800s" in text
    assert "no GPU — CPU only" in text
    assert "local CPU subprocess" in text
    assert "Slurm" not in text
    assert "no GPU is available" not in text


def test_compute_description_skypilot_with_accelerator() -> None:
    text = _compute_description(
        ComputeTarget(
            envelope=ResourceEnvelope(cpus=4, memory_mb=16384, wallclock_seconds=7200),
            accelerator="A30:1",
            remote=True,
        )
    )
    assert (
        "4 CPU core(s), 16384 MB RAM, 1x A30 GPU (CUDA), and a hard wall-clock cap of 7200s" in text
    )
    assert "Slurm compute node" in text
    assert "uv python install 3.14" in text
    assert "not under the wall-clock timer" in text


def test_compute_description_skypilot_cpu_only_and_bare_accelerator_name() -> None:
    cpu = _compute_description(ComputeTarget(remote=True))
    assert "no GPU — CPU only" in cpu
    assert "Slurm" in cpu
    assert "2x A100 GPU (CUDA)" in _compute_description(ComputeTarget(accelerator="A100:2"))
    assert "1x A30 GPU (CUDA)" in _compute_description(ComputeTarget(accelerator="A30"))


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


def test_render_agent_prompt_asks_for_activity_and_judges_against_the_paper() -> None:
    prompt = " ".join(render_agent_prompt(_ctx(), "http://host:9000/mcp").split())
    assert "Call set_activity each time you submit runs" in prompt
    assert "to the paper's reported numbers (`paper_metrics`)" in prompt


def test_render_agent_prompt_names_the_linked_repository() -> None:
    plain = render_agent_prompt(_ctx(), "http://host:9000/mcp")
    assert "The submitter linked" not in plain
    ctx = _ctx().model_copy(update={"repository_url": "https://github.com/tkipf/pygcn"})
    prompt = render_agent_prompt(ctx, "http://host:9000/mcp")
    assert (
        "The submitter linked this repository for the paper: https://github.com/tkipf/pygcn"
        in prompt
    )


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
        _ctx(),
        "http://x/mcp",
        compute=ComputeTarget(envelope=ResourceEnvelope(wallclock_seconds=7200)),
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


# --------------------------------------------------------------------------- #
# compute_target_from_env                                                     #
# --------------------------------------------------------------------------- #


def test_compute_target_from_env_subprocess_default(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in (
        "WORKER_BACKEND",
        "PAPERSTEIN_RUN_CPUS",
        "PAPERSTEIN_RUN_MEMORY_MB",
        "PAPERSTEIN_RUN_WALLCLOCK_SECONDS",
    ):
        monkeypatch.delenv(name, raising=False)
    target = agent_runner.compute_target_from_env()
    assert target == ComputeTarget(envelope=ResourceEnvelope())
    assert not target.remote


def test_compute_target_from_env_skypilot_caps_wallclock(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("WORKER_BACKEND", "skypilot")
    monkeypatch.setenv("SKYPILOT_ACCELERATOR", "A30:1")
    monkeypatch.setenv("PAPERSTEIN_RUN_CPUS", "4")
    monkeypatch.setenv("PAPERSTEIN_RUN_WALLCLOCK_SECONDS", "999999")
    target = agent_runner.compute_target_from_env()
    assert target.remote
    assert target.accelerator == "A30:1"
    assert target.envelope.cpus == 4
    assert target.envelope.wallclock_seconds == 4 * 3600
    skypilot_text = _compute_description(target)
    assert "1x A30 GPU (CUDA)" in skypilot_text
    assert "14400s" in skypilot_text


def test_compute_target_from_env_skypilot_short_wallclock_kept(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("WORKER_BACKEND", "skypilot")
    monkeypatch.setenv("SKYPILOT_ACCELERATOR", "")
    monkeypatch.setenv("PAPERSTEIN_RUN_WALLCLOCK_SECONDS", "7200")
    target = agent_runner.compute_target_from_env()
    assert target.accelerator is None
    assert target.envelope.wallclock_seconds == 7200


def test_render_agent_prompt_forks_into_the_github_org() -> None:
    prompt = render_agent_prompt(_ctx(), "http://host:9000/mcp", github_owner="SomeOrg")
    # The "--org ... --clone" form wraps across a line in the prompt; check its parts.
    assert "gh repo fork <owner>/<repo> --org SomeOrg" in prompt
    assert "gh repo clone SomeOrg/<repo>" in prompt
    assert "paperstein-bot" not in prompt


def test_render_agent_prompt_uses_a_per_project_branch_and_reports_its_url() -> None:
    prompt = render_agent_prompt(_ctx(), "http://host:9000/mcp", github_owner="SomeOrg")
    branch = f"paperstein/{UUID(int=1)}"
    assert f"git switch -c {branch}" in prompt
    assert f"git push -u origin {branch}" in prompt
    assert f'repo_url="https://github.com/SomeOrg/<repo>/tree/{branch}"' in prompt
    assert "never commit to or push `main`" in prompt


def test_render_agent_prompt_forbids_writing_outside_the_org() -> None:
    prompt = render_agent_prompt(_ctx(), "http://host:9000/mcp", github_owner="SomeOrg")
    assert "Write to GitHub only inside the `SomeOrg` organization" in prompt
    assert (
        "Never open pull\n   requests, issues, discussions, or comments on the original" in prompt
    )
    assert "never push to a remote outside `SomeOrg`" in prompt


def test_github_owner_defaults_and_reads_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("PAPERSTEIN_GITHUB_ORG", raising=False)
    assert agent_runner.github_owner() == "Paperstein"
    monkeypatch.setenv("PAPERSTEIN_GITHUB_ORG", "OtherOrg")
    assert agent_runner.github_owner() == "OtherOrg"
