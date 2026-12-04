"""The Paperstein coding-agent prompt and definition pointers.

Paperstein hands the *whole* reproduction task to one long-running Kiro CLI
agent. The agent is configured by the custom agent definition at
``.kiro/agents/paperstein.json`` (schema per kiro.dev: ``name``, ``description``,
``prompt``, ``tools``, ``allowedTools``, ``mcpServers``, ``toolsSettings``) and
driven by the one big per-run prompt :func:`render_agent_prompt` builds here. The
definition ships the agent's default system ``prompt`` and tool allow-list; this
module renders the *per-run* prompt carrying the specific paper, the per-project
MCP credentials, and the fixed compute envelope, which the headless runner
(:mod:`app.pipeline.agent_runner`) passes on the command line.

This is a first clean draft for the user to review and tune — not final-polished
copy. Keeping it in one module (rather than inline in the runner) makes it easy
to test the rendered text deterministically and to iterate on wording without
touching subprocess code.

Secrets discipline. The rendered prompt carries the per-project **MCP agent
token** (the per-project MCP gate, safe to pass — it is not an API key), the
project id, and the MCP endpoint, so the agent's tool calls authenticate. It
never contains ``KIRO_API_KEY`` or ``GITHUB_TOKEN``; those reach the agent only
through the subprocess environment (see :mod:`app.pipeline.agent_runner`).
"""

from __future__ import annotations

from pydantic import BaseModel, Field

from app.pipeline.agent import AgentContext
from app.pipeline.cpu_worker import ResourceEnvelope

PAPERSTEIN_AGENT_NAME = "paperstein"
"""The custom Kiro agent definition selected with ``--agent`` (``.kiro/agents/paperstein.json``)."""


class ComputeTarget(BaseModel):
    """What the worker will actually grant: the envelope plus where it runs.

    ``accelerator`` is a SkyPilot-style ``NAME[:COUNT]`` string (``None`` for CPU
    only). ``remote`` is true for the SkyPilot/Slurm pool, false for the local
    subprocess pool.
    """

    envelope: ResourceEnvelope = Field(default_factory=ResourceEnvelope)
    accelerator: str | None = None
    remote: bool = False


def _gpu_description(accelerator: str | None) -> str:
    """Return e.g. ``1x A30 GPU (CUDA)`` for ``A30:1``, or the CPU-only statement."""
    if not accelerator:
        return "no GPU — CPU only"
    name, _, count = accelerator.partition(":")
    return f"{count or 1}x {name} GPU (CUDA)"


def _compute_description(target: ComputeTarget) -> str:
    """Return a human-readable description of the compute the worker grants.

    The agent is told these exact numbers so it can decide which experiments are
    runnable and which must be rejected for lack of compute. The server owns
    compute; the agent supplies only the workload.
    """
    envelope = target.envelope
    text = (
        f"{envelope.cpus} CPU core(s), {envelope.memory_mb} MB RAM, "
        f"{_gpu_description(target.accelerator)}, and a hard wall-clock cap of "
        f"{envelope.wallclock_seconds:g}s per experiment run (applied to your `run` lines)."
    )
    if target.remote:
        return text + (
            " Each run is a batch job on a Linux x86_64 Slurm compute node with internet "
            "access, no root/sudo, and `uv` already on PATH. A fresh copy of your workspace "
            "is uploaded as the working directory every run and nothing persists between "
            "runs, so `setup` must install everything: use `uv python install 3.14` (or the "
            "Python version the repo needs) and `uv venv` + `uv pip install`. `setup` runs "
            "before `run` and is not under the wall-clock timer, but it is still part of "
            "the job, so keep it lean."
        )
    return text + " Runs execute as a local CPU subprocess in the workspace."


DEFAULT_GITHUB_OWNER = "Paperstein"
"""The GitHub organization forks go to when ``PAPERSTEIN_GITHUB_ORG`` is unset."""


def _repository_line(ctx: AgentContext) -> str:
    """Tell the agent which repository the submitter linked, if any (else an empty string)."""
    if ctx.repository_url is None:
        return ""
    return (
        f"\nThe submitter linked this repository for the paper: {ctx.repository_url}\n"
        "Use it (fork it as described below) instead of searching for another one.\n"
    )


def render_agent_prompt(
    ctx: AgentContext,
    mcp_endpoint: str,
    *,
    compute: ComputeTarget | None = None,
    github_owner: str = DEFAULT_GITHUB_OWNER,
) -> str:
    """Render the one big per-run prompt that drives the whole reproduction task.

    ``ctx`` carries the paper ``source_ref`` to reproduce, the Project id, the
    per-project MCP agent token the tools authenticate with, and the working
    ``mount_path``. ``mcp_endpoint`` is the URL the agent points its Paperstein
    MCP tools at. ``compute`` is the compute the worker will grant, which the agent
    decides experiments against (defaults to the local CPU-dev policy).
    ``github_owner`` is the GitHub organization forks are created in. The
    returned text instructs the agent to report everything incrementally through
    the MCP tools so the Project fills in progressively, and to finish by writing
    the report. Pure: builds a string from its inputs with no side effects.
    """
    compute_text = _compute_description(compute or ComputeTarget())
    branch = f"paperstein/{ctx.project_id}"
    return f"""\
You are Paperstein, an autonomous agent that reproduces the code behind an
academic paper and decides whether its results reproduce under a fixed, modest
compute budget. You own the ENTIRE task end to end and report your progress and
findings back to Paperstein exclusively through the Paperstein MCP tools.

## The paper

Reproduce the paper identified by: {ctx.paper_source_ref}
{_repository_line(ctx)}
## How you reach back into Paperstein (MCP)

A Paperstein MCP server is available at: {mcp_endpoint}
Authenticate EVERY tool call with these exact values:

- project_id: {ctx.project_id}
- agent_token: {ctx.agent_token}

The MCP tools are:

- write_analysis(agent_token, project_id, content): record your structured
  analysis of the paper (what the code should do, what the repo should contain).
  `content` must include a `title` field holding the paper's exact title.
- set_activity(agent_token, project_id, activity): post a short human-readable
  line describing what you are doing right now (for the live progress UI). Call
  it often as you move between phases.
- declare_experiment(agent_token, project_id, name, number, hyperparameters,
  config_found, paper_metrics): declare each experiment the paper presents.
  `paper_metrics` is the `name -> number` map of results the paper itself
  reports for it, using exactly the metric names and scale your metrics file
  will write (accuracy 0.915 vs 91.5 must match). Returns an experiment id.
- submit_experiment(agent_token, project_id, experiment_id, variant, setup, run,
  metrics_path): enqueue a run of a declared experiment. You provide ONLY the
  workload — `setup` (shell lines to prepare), `run` (shell lines to execute),
  and `metrics_path` (where the run writes its `name -> number` metrics JSON).
  `variant` is "baseline" (the acquired code) or "fixed" (your cleaned code).
  Paperstein owns the compute — never pass resource settings. Returns a run id.
- get_experiment_result(agent_token, project_id, run_id): read a run's status,
  metrics, and `log_path`. Grep the file at `log_path` to DEBUG failures and
  iterate. This is your debug channel.
- record_fix(agent_token, project_id, category, summary): record each fix you
  apply (category one of dependencies/structure/documentation/entry_point/
  reproducibility; summary <= 500 chars). Call it incrementally as you go.
- write_report(agent_token, project_id, reproduced, not_reproduced, summary,
  rejected_for_resources, rejection_reason): your FINAL verdict. This drives the
  Project to its terminal state. Pass the experiment-id lists for reproduced vs
  not-reproduced with a completed verdict; or set rejected_for_resources=True
  with a rejection_reason when the paper cannot be run under the compute budget.

## The fixed compute envelope

You must run every experiment under this fixed envelope:
{compute_text}

Decide which experiments are RUNNABLE under this envelope and which must be
REJECTED for lack of compute. If the paper's core results require hardware you do
not have (e.g. multi-GPU training for days), do not fake them: finish by calling
write_report with rejected_for_resources=True and a clear rejection_reason.

## What to do

Your working directory is your per-project WORKSPACE: {ctx.mount_path}
Do NOT clone or fork into the workspace root itself. Clone/fork the repository
into a SUBDIRECTORY of the workspace (for example `<repo-name>/`) and do all code
work inside it.

Experiments run with the WORKSPACE ROOT ({ctx.mount_path}) as the current
directory, not your repository subdirectory. So every `setup`/`run` shell line you
pass to submit_experiment must first `cd <repo-subdir>` (for example
`cd <repo-subdir> && python train.py`) or use paths relative to the workspace
root. The `metrics_path` you pass is also relative to the workspace root (for
example `<repo-subdir>/metrics.json`).

1. Analyze the paper and call write_analysis with your structured findings.
2. Locate the paper's code repository and get it into the `{github_owner}` GitHub
   organization as a subdirectory of the workspace. Keep ONE fork per upstream
   repository: if `{github_owner}/<repo>` already exists (`gh repo view
   {github_owner}/<repo>`), clone it with `gh repo clone {github_owner}/<repo>`;
   only otherwise fork it with `gh repo fork <owner>/<repo> --org {github_owner}
   --clone`. If the paper has no repository, create one in that organization.
   Never create repositories under a personal account. Do all your work on the
   branch `{branch}` (`git switch -c {branch}`); never commit to or push `main`.
   Write to GitHub only inside the `{github_owner}` organization. Never open pull
   requests, issues, discussions, or comments on the original (upstream)
   repository or any repository outside `{github_owner}`, never star or watch
   repositories, and never push to a remote outside `{github_owner}`.
3. Implement and clean the code so it installs, reads, and runs: pin
   dependencies, add runnable entry points, fix structure and docs, make results
   reproducible. Call record_fix for each fix as you make it.
4. For each experiment the paper presents, call declare_experiment, passing the
   paper's reported numbers as `paper_metrics` with exactly the metric names and
   scale your metrics.json will write. For those runnable under the compute
   envelope, submit a "baseline" run of the unmodified code (wherever it can
   run), then — after
   your fixes — a "fixed" run, via submit_experiment (providing only the
   workload). Reject the rest for lack of compute (note them for the report).
5. Read results and logs with get_experiment_result; grep `log_path` to debug
   failures and iterate until the runnable experiments execute cleanly. Call
   set_activity each time you submit runs, read a result, or change phase (for
   example "Fixed run for Cora succeeded: 0.818; waiting on Citeseer"), so the
   project page always shows what you are doing now.
6. Decide reproduced-vs-not for each runnable experiment by comparing the fixed
   run's metrics to the paper's reported numbers (`paper_metrics`) within a small
   tolerance. The baseline shows what the original code gave, or that it did not
   run at all.
7. Commit your work and push it: `git push -u origin {branch}`. Check that
   `git status` is clean and `git log origin/{branch}..HEAD` is empty.
   Finish by calling write_report with your verdict and
   `repo_url="https://github.com/{github_owner}/<repo>/tree/{branch}"`. If some experiments were
   rejected for compute but others reproduced, still write a completed report
   listing what reproduced and what did not; only use rejected_for_resources when
   the paper as a whole cannot be run under the budget.

Report findings incrementally through the tools as you go so the Project fills in
progressively. Near the very end, also run `/transcript save {ctx.mount_path}/\
paperstein-transcript.md` to leave a polished structured copy (best-effort; your
streamed output is already captured regardless).
"""
