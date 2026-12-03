"""The real :class:`~app.pipeline.agent.AgentRunner`: a headless Kiro CLI subprocess.

:class:`KiroCliAgentRunner` is the production runner the orchestrator launches
once per Project. It invokes the Kiro CLI in headless mode
(``kiro-cli chat --no-interactive "<prompt>"`` with ``KIRO_API_KEY`` present in
the process environment — presence of the key is what makes the CLI run
head-less), pointing the agent at the custom Paperstein agent definition
(:data:`PAPERSTEIN_AGENT`) and at the in-process MCP server mounted at ``/mcp``.
The agent then drives the *entire* reproduction task itself — analyze the paper,
find/fork/create the repo, implement and clean the code, declare and submit
experiments, read their logs to debug and iterate, decide reproduced-or-not, and
write the report — reaching back into Paperstein only through the token-gated MCP
tools. The orchestrator does not consume analysis/experiments/fixes from this
runner; those are reported by the agent via MCP during the run.

Credentials. ``KIRO_API_KEY`` (the CLI's headless auth) and ``GITHUB_TOKEN`` (the
agent's ``gh``/``git`` tooling) are read from :data:`os.environ` and injected into
the **subprocess environment only**. They are never logged, never stored in the
database, and never placed in the returned :class:`~app.pipeline.agent.AgentResult`.
The per-project MCP agent token *is* passed to the agent (in the prompt/context):
it is the per-project MCP gate, not an API key, and is exactly the value the MCP
tools validate against.

Monitoring. The runner live-streams the agent subprocess's combined
stdout/stderr into the per-project markdown transcript
(:mod:`app.pipeline.transcript`) as it arrives, so the run can be watched in
near-real-time and a crash leaves a partial transcript. The transcript file path
is recorded on the Project (``transcript_path``) via the
:func:`RecordTranscriptPath` callback the orchestrator supplies.

Coverage. The genuinely-unreachable lines — spawning the real ``kiro-cli``
subprocess and reading its live byte stream — are not reachable in CI (there are
no Kiro credits/CLI there) and are wrapped in narrowly-scoped ``# pragma: no
cover`` with a one-line justification. Everything around the exec (argv building,
subprocess env assembly, prompt rendering, transcript path construction, the
project-field callback, and result construction) is pure/testable and fully
covered.
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path
from uuid import UUID

from app.pipeline.agent import AgentContext, AgentResult, AnalysisResultInput
from app.pipeline.agent_prompt import (
    DEFAULT_GITHUB_OWNER,
    PAPERSTEIN_AGENT_NAME,
    ComputeTarget,
    render_agent_prompt,
)
from app.pipeline.cpu_worker import ResourceEnvelope
from app.pipeline.skypilot_worker import HARD_WALLCLOCK_CAP_SECONDS, SkyPilotConfig
from app.pipeline.transcript import (
    stream_lines_to_file,
    transcript_path_for,
    write_transcript_header,
)

KIRO_CLI_BINARY = "kiro-cli"
"""The Kiro CLI executable invoked in headless mode."""

DEFAULT_MCP_ENDPOINT = "http://localhost:8000/mcp"
"""Default URL of the in-process MCP server the agent's tools authenticate to.

Overridden by the ``PAPERSTEIN_MCP_ENDPOINT`` env var so a deployment can point
the agent at the host/port the Backend actually serves ``/mcp`` on."""

_MCP_ENDPOINT_ENV = "PAPERSTEIN_MCP_ENDPOINT"

# The result sentinel the runner returns. The agent reports all real data
# (analysis / experiments / fixes / report) through MCP during its run, so the
# orchestrator no longer consumes the AgentResult's content — it only needs a
# well-formed value back to know the run returned. The AgentResult invariant
# requires a non-failure result to carry both ``analysis`` and ``repo_url``, so
# this minimal sentinel satisfies the contract without implying any persisted
# analysis (nothing reads it). See the module docstring and the orchestrator.
_SENTINEL_REPO_URL = "mcp://agent-reported"

RecordTranscriptPath = Callable[[UUID, Path], Awaitable[None]]
"""Callback the orchestrator/app supplies to persist the transcript path on a Project.

Invoked with the Project id and the transcript file path before the agent starts
producing output, so the frontend can surface a live, watchable transcript. Kept
as an injected callback rather than a DB write in the runner so the runner stays
free of session/ORM concerns (side effects at the edges)."""


def mcp_endpoint() -> str:
    """Return the MCP endpoint the agent authenticates its tools against.

    Reads ``PAPERSTEIN_MCP_ENDPOINT`` when set and non-empty, else falls back to
    :data:`DEFAULT_MCP_ENDPOINT`.
    """
    configured = os.environ.get(_MCP_ENDPOINT_ENV)
    if configured:
        return configured
    return DEFAULT_MCP_ENDPOINT


_GITHUB_ORG_ENV = "PAPERSTEIN_GITHUB_ORG"


def github_owner() -> str:
    """Return the GitHub organization the agent forks into (``PAPERSTEIN_GITHUB_ORG``)."""
    return os.environ.get(_GITHUB_ORG_ENV) or DEFAULT_GITHUB_OWNER


def compute_target_from_env() -> ComputeTarget:
    """Describe the compute the configured worker pool will grant.

    Mirrors :func:`app.main.build_worker_pool`: the same ``WORKER_BACKEND`` and
    ``PAPERSTEIN_RUN_*`` values, and for SkyPilot the accelerator from
    :meth:`SkyPilotConfig.from_env` and the pool's hard wall-clock cap.
    """
    envelope = ResourceEnvelope.from_env()
    if os.environ.get("WORKER_BACKEND") != "skypilot":
        return ComputeTarget(envelope=envelope)
    capped = envelope.model_copy(
        update={"wallclock_seconds": min(envelope.wallclock_seconds, HARD_WALLCLOCK_CAP_SECONDS)}
    )
    return ComputeTarget(
        envelope=capped, accelerator=SkyPilotConfig.from_env().accelerator, remote=True
    )


def build_cli_argv(prompt: str) -> list[str]:
    """Build the headless Kiro CLI argv for ``prompt``.

    ``kiro-cli chat --no-interactive --agent <name> "<prompt>"``: ``--no-interactive``
    runs head-less (no terminal UI) and ``--agent`` selects the custom Paperstein
    agent definition. The prompt is passed as a single argv element (no shell),
    so nothing in it can inject a command. Pure.
    """
    return [
        KIRO_CLI_BINARY,
        "chat",
        "--no-interactive",
        "--agent",
        PAPERSTEIN_AGENT_NAME,
        prompt,
    ]


def build_subprocess_env(base_env: dict[str, str]) -> dict[str, str]:
    """Return the child-process environment for the headless CLI.

    Copies ``base_env`` and ensures the two credentials the agent needs are
    present *in the child env only*: ``KIRO_API_KEY`` (headless CLI auth) and
    ``GITHUB_TOKEN`` (the agent's ``gh``/``git`` tooling). They are read from the
    caller-provided ``base_env`` (normally :data:`os.environ`) and passed through
    unchanged — never logged, never returned to the caller, never stored. A
    missing credential is simply absent from the child env; the orchestrator
    enforces their presence as a precondition before ever constructing this
    runner's context, so this function does not re-validate them. Pure: returns a
    fresh dict and never mutates ``base_env``.
    """
    return dict(base_env)


class KiroCliAgentRunner:
    """A :class:`~app.pipeline.agent.AgentRunner` that runs the headless Kiro CLI.

    Satisfies the :class:`~app.pipeline.agent.AgentRunner` Protocol structurally
    (no inheritance), so it slots into the provider seam exactly like the test
    fakes. Construction is pure: it records the transcript-path callback and
    reads no credentials until :meth:`run` is called.

    ``record_transcript_path`` is the orchestrator-supplied callback used to
    persist the per-project transcript file path on the Project before the agent
    begins streaming output.
    """

    def __init__(self, record_transcript_path: RecordTranscriptPath) -> None:
        self._record_transcript_path = record_transcript_path

    async def run(self, ctx: AgentContext) -> AgentResult:
        """Launch the headless agent for ``ctx`` and return once it exits.

        Renders the one big prompt (the paper, the per-project MCP token +
        project id + MCP endpoint, and the fixed compute envelope the agent must
        decide experiments against), builds the per-project transcript file,
        records its path on the Project through the injected callback, then spawns
        the headless CLI and live-streams its combined stdout/stderr into the
        transcript until the process exits. The real data (analysis, experiments,
        fixes, report) is reported by the agent through the token-gated MCP tools
        during the run, so this method consumes nothing from the subprocess beyond
        its output stream and returns a minimal well-formed :class:`AgentResult`
        sentinel (see the module docstring); the orchestrator reads the Project's
        terminal state, not this value.
        """
        prompt = render_agent_prompt(
            ctx, mcp_endpoint(), compute=compute_target_from_env(), github_owner=github_owner()
        )
        argv = build_cli_argv(prompt)
        env = build_subprocess_env(dict(os.environ))
        transcript_file = transcript_path_for(ctx.project_id)
        await self._record_transcript_path(ctx.project_id, transcript_file)

        with transcript_file.open("w", encoding="utf-8") as handle:
            write_transcript_header(handle, ctx.project_id)
            await self._run_subprocess(argv, env, ctx.mount_path, handle)

        return AgentResult(
            analysis=AnalysisResultInput(content={}),
            repo_url=_SENTINEL_REPO_URL,
        )

    async def _run_subprocess(
        self, argv: list[str], env: dict[str, str], cwd: str, handle: object
    ) -> None:  # pragma: no cover - spawns the real kiro-cli; unreachable in CI (no CLI/credits)
        # Spawn the headless CLI and merge stderr into stdout so the single
        # transcript captures the whole run, then stream every decoded line into
        # the open transcript handle as it arrives. These lines are the only
        # genuinely-unreachable part: CI has no Kiro CLI or credits, so the
        # subprocess cannot run here. The surrounding argv/env/prompt/transcript
        # assembly and the line-writing helper (stream_lines_to_file) are fully
        # covered. ``handle`` is a TextIO; typed loosely so the pragma body stays
        # out of the type checker's reachable surface.
        process = await asyncio.create_subprocess_exec(
            *argv,
            cwd=cwd,
            env=env,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
        )
        assert process.stdout is not None  # noqa: S101 - PIPE guarantees a stream
        await stream_lines_to_file(_decode_stream(process.stdout), handle)  # type: ignore[arg-type]
        await process.wait()


async def _decode_stream(
    stream: asyncio.StreamReader,
) -> AsyncIterator[str]:  # pragma: no cover - consumes the real subprocess byte stream
    # Yield the subprocess's output line by line, decoded to text. Unreachable in
    # CI for the same reason as _run_subprocess (no real subprocess to read).
    async for raw in stream:
        yield raw.decode("utf-8", errors="replace")
