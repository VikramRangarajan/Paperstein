# Design Document

## Overview

Paperstein's backend is a Python 3.14 / FastAPI service. A user submits an academic paper (and optionally its repository). The backend launches one autonomous coding agent, the headless Kiro CLI, as a subprocess in a per-project workspace. The agent analyzes the paper, forks and cleans the repository, declares and runs the paper's experiments, and decides whether each one reproduced. It reports everything back through MCP tools served by the backend. The output is a cleaned branch on a GitHub fork plus a persisted **Report**.

The ownership boundary is the **Team**; the actor is the **User**. The **Project** is the per-paper unit of work and carries the lifecycle.

This document was rewritten to match the implementation. The first design had the backend drive a staged pipeline (analyze, fork, fix, verify) with the agent in a Docker container. That moved into the agent: the backend now launches the agent, serves its tools, runs its experiments, and records the outcome.

Decisions that shape the code:

- **A three-step lifecycle.** `ProjectStatus` is `submitted → running → completed | failed | rejected`. `running` is the only active state. The three terminal states are absorbing. All changes go through `advance_status` in `app/pipeline/status.py`. (Req 2, 15)
- **The agent is the pipeline.** One `kiro-cli chat --no-interactive --agent paperstein` process does analysis, repository work, fixes, experiments, and the verdict. The backend does not analyze, fork, clone, commit, or verify. (Req 2, 3, 4, 14)
- **The agent is a local subprocess, not a container.** It runs on the host with the project's workspace as its working directory. `ContainerService` is still defined as a Protocol, but nothing implements or calls it. (Req 8, 23)
- **MCP is the agent's only way back in.** Tools are served in-process at `/mcp` and gated by a per-project token. (Req 22)
- **Compute belongs to the server.** The agent sends only a workload (`setup`, `run`, `metrics_path`). The server picks where it runs and under what limits. (Req 13)
- **`rejected` is not `failed`.** `rejected` means the reproduction is possible in principle but not within the compute grant. It carries a `rejection_reason`. (Req 15)
- **Fixed value sets are `Literal` aliases** (`Role`, `Visibility`, `ProjectStatus`, `FixCategory`, `RunVariant`, `RunStatus`), stored as plain strings.
- **Postgres everywhere**, with pgvector for Knowledge Base embeddings. No SQLite. (Req 6)
- **Real authentication.** Passwords are hashed with bcrypt and sessions are JWTs. (Req 9, 21)
- **No durability, but no zombies.** The agent subprocess and the experiment queue live in the backend process. On startup the backend fails the queued or running runs and launched, running projects a previous process left behind. (Req 24)
- **Two independent wall-clock caps**, both defaulting to 3600 seconds: the end-to-end agent budget (`failed` on breach) and the per-experiment cap (`rejected` on breach). (Req 2.4, 13.4)
- **One fork per upstream repository, one branch per project.** Forks live in one GitHub organization (`PAPERSTEIN_GITHUB_ORG`, default `Paperstein`). The agent works on `paperstein/<project_id>`. (Req 3)
- **UUID4 primary keys** and UTC `created_at` timestamps.

## Architecture

### System context

```mermaid
flowchart TB
    client["API_Client (frontend)"] -->|"/api/* (JWT bearer)"| api["FastAPI app (app/main.py)"]

    subgraph backend["Backend process (host)"]
        api --> routes["Routes (app/routes/*)"]
        routes --> db[("Postgres + pgvector")]
        routes -->|launch_pipeline| orch["Orchestrator (asyncio task)"]
        orch --> runner["KiroCliAgentRunner"]
        mcp["MCP server at /mcp (token-gated tools)"] --> db
        mcp --> queue["ExperimentQueue (one run at a time)"]
        queue --> pool["WorkerPool"]
    end

    runner -->|"subprocess, cwd = workspace"| agent["kiro-cli (agent paperstein)"]
    agent -->|"MCP tool calls + agent_token"| mcp
    agent -->|"gh + git (GITHUB_TOKEN)"| github["GitHub org: fork + branch per project"]
    pool -->|"WORKER_BACKEND=subprocess"| local["Local subprocess in the workspace"]
    pool -->|"WORKER_BACKEND=skypilot"| sky["SkyPilot job on a Slurm cluster"]
```

The agent and the experiment workers read and write the same per-project workspace directory on the backend host. For SkyPilot, the workspace is uploaded to the cluster for each run and the metrics and log come back through the job log.

### Module layout (`backend/app/`)

| Path | Responsibility |
| --- | --- |
| `main.py` | App factory, lifespan (validate `DATABASE_URL` and `JWT_SECRET`, create tables, recover interrupted work, start the queue, register seams, compose the MCP lifespan), `build_worker_pool`. |
| `db.py` | Async engine and session factory from `DATABASE_URL`; `create_tables` (pgvector extension, missing tables, stale-schema check). |
| `models.py` | SQLModel entities and `Literal` aliases, plus the `RunSpec` model. |
| `security.py`, `deps.py` | bcrypt hashing and HS256 JWTs (12 hour lifetime); `get_current_user`, `require_team_member`, `require_team_leader`. |
| `agent_auth.py` | The shared per-project token gate used by the MCP tools and the internal route. |
| `mcp_server.py` | The seven MCP tools. |
| `routes/` | `health`, `config`, `auth` (sign-up, login), `me`, `teams`, `projects`, `sessions`, `knowledge`, `feed`, `internal`. |
| `knowledge.py`, `embeddings.py` | Knowledge Base helpers; `EmbeddingService` and `EdgeBuilder` seams with default network-free implementations. |
| `seed.py` | Dev seed (`python -m app.seed`); writes rows directly and never launches the pipeline. |
| `pipeline/launch.py` | Schedules `run_pipeline` as a background task. |
| `pipeline/orchestrator.py` | The launcher (see below). |
| `pipeline/status.py` | `LEGAL_TRANSITIONS`, `advance_status`, `is_terminal`. |
| `pipeline/workspace.py` | Per-project workspace path and agent-definition provisioning. |
| `pipeline/agent.py`, `agent_runner.py`, `agent_prompt.py` | `AgentRunner` Protocol and context types; `KiroCliAgentRunner`; the per-run prompt. |
| `pipeline/transcript.py` | Transcript path and line streaming. |
| `pipeline/queue.py`, `enqueue.py` | `ExperimentQueue`; creating and enqueueing a run. |
| `pipeline/containers.py` | `WorkerPool` and `ExperimentOutcome`; also the unused `ContainerService` Protocol. |
| `pipeline/cpu_worker.py`, `skypilot_worker.py`, `metrics_io.py` | The two `WorkerPool` implementations and metrics/log helpers. |
| `pipeline/report.py`, `verify.py` | `persist_report`; the `reproduced` comparison. |
| `pipeline/recovery.py` | Startup recovery. |
| `pipeline/providers.py` | Seams for the agent runner, worker pool, queue, embedding service, and edge builder (and the unused container service). |

### The pipeline

```mermaid
sequenceDiagram
    participant R as POST /api/teams/{id}/projects
    participant O as Orchestrator
    participant A as kiro-cli (agent)
    participant M as MCP tools (/mcp)
    participant Q as ExperimentQueue
    participant W as WorkerPool

    R->>O: launch_pipeline(project_id, user_id)
    O->>O: submitted -> running, stamp pipeline_started_at
    O->>O: check KIRO_API_KEY and GITHUB_TOKEN
    O->>O: create workspace, copy agent definition
    O->>O: mint agent_token, record AgentSession
    O->>A: spawn under the end-to-end budget (cwd = workspace)
    A->>M: write_analysis, set_activity
    A->>M: declare_experiment (config_found, paper_metrics)
    A->>A: gh fork/clone, git branch paperstein/<project_id>, fix code
    A->>M: record_fix
    A->>M: submit_experiment (baseline / fixed, RunSpec)
    M->>Q: enqueue run
    Q->>W: run_experiment(run, workspace), one at a time
    W-->>Q: ExperimentOutcome (metrics, log file, cap_exceeded)
    A->>M: get_experiment_result (status, metrics, log_path, tail)
    A->>A: git push origin paperstein/<project_id>
    A->>M: write_report(reproduced, not_reproduced, summary, repo_url)
    M->>M: running -> completed (or rejected), persist Report
    A-->>O: process exits
    O->>O: if still not terminal: running -> failed
```

What the orchestrator does (`pipeline/orchestrator.py`), in order:

1. Load the Project. An unknown id is a no-op.
2. Stamp `pipeline_started_at` in `project_metadata` and advance `submitted → running`.
3. Fail the Project if `KIRO_API_KEY` or `GITHUB_TOKEN` is absent or empty.
4. Provision the workspace (`pipeline/workspace.py`). A missing or invalid agent definition fails the Project.
5. Mint the agent token into `project_metadata['agent_token']` and record an `AgentSession` with the workspace path.
6. Call `AgentRunner.run` once under `asyncio.wait_for(budget)`. A timeout cancels the agent and fails the Project. Any other exception fails the Project with the secret values redacted. The budget defaults to 3600 seconds.
7. Refresh the Project. If it is not terminal, fail it. The agent is supposed to end the run by calling `write_report`.

`KiroCliAgentRunner` renders the prompt, records the transcript path on the Project, spawns `kiro-cli chat --no-interactive --agent paperstein <prompt>` with `cwd` set to the workspace, and streams the combined stdout and stderr into the transcript file. It returns a placeholder `AgentResult`; nothing reads it. The spawning lines are excluded from coverage because CI has no Kiro CLI or credits.

### State machine

```mermaid
stateDiagram-v2
    [*] --> submitted
    submitted --> running
    running --> completed
    running --> failed
    running --> rejected
    completed --> [*]
    failed --> [*]
    rejected --> [*]
```

| Edge | Cause |
| --- | --- |
| `submitted → running` | The orchestrator starts. |
| `running → completed` | The agent calls `write_report` with a completed verdict. |
| `running → rejected` | The agent calls `write_report` with `rejected_for_resources=true`, or an experiment run breaches the wall-clock cap or memory ceiling. |
| `running → failed` | Missing credential, missing agent definition, agent budget exceeded, agent crash, agent exit without a report, or startup recovery. |

`is_terminal` is derived from `LEGAL_TRANSITIONS`, so the terminal set cannot drift from the graph.

### Experiments and workers

- **Submitting.** `submit_experiment` checks that the Experiment belongs to the authorized Project, builds a `RunSpec`, creates a `queued` `ExperimentRun` with the `run_spec` column set, and enqueues its id.
- **Queue.** `ExperimentQueue` is serial by default (one consumer task, so at most one run is `running`); up to `PAPERSTEIN_PARALLEL_RUNS` consumers run concurrently, only with the SkyPilot worker. The run's DB session is closed before the worker call and the outcome is saved in a fresh one. `_reject` locks the Project row (`FOR UPDATE`) before checking the transition. An exception in one run is logged and does not stop the consumer. `stop()` drains the queue before cancelling the consumer.
- **Per-run flow.** The queue marks the run `running`, resolves the project workspace, and calls `get_worker_pool().run_experiment(run, workspace)` under `asyncio.wait_for(wallclock)`. It then stores `metrics`, `status`, `artifact_ref` (the log file path), and `finished_at`.
- **Resource breach.** A timeout, or `cap_exceeded` in the outcome, marks the run `failed` and calls `_reject`. `_reject` moves a `running` Project to `rejected` and persists the Report. If the Project is already terminal it records the reason and leaves the status alone, because moving out of a terminal state is illegal and would kill the consumer.
- **`SubprocessWorkerPool`** (default). A run with a `RunSpec` executes its `setup` lines and then its `run` lines through a shell in the workspace, then reads `metrics_path`. A run without one executes `python experiment.py --experiment-id <id> --variant <v>` without a shell. Stdout and stderr go to one log file per run. On Linux the memory ceiling uses `RLIMIT_AS`; on macOS it is not enforced.
- **`SkyPilotWorkerPool`** (`WORKER_BACKEND=skypilot`). It builds a SkyPilot task from the same `RunSpec` and `ResourceEnvelope`, launches it against `SKYPILOT_INFRA` (for example `slurm/scholar`) with an optional accelerator, enforces the time limit on the cluster, bootstraps `uv` on the node, returns metrics through the job log, and tears the cluster down. Time-limit and out-of-memory states become `cap_exceeded`. SDK calls go through a `SkyClient` Protocol so tests use a fake; a live smoke test is opt-in. Details and the verified Scholar run are in `.kiro/specs/skypilot-slurm`.
- **Resource envelope.** `ResourceEnvelope.from_env()` reads `PAPERSTEIN_RUN_CPUS`, `PAPERSTEIN_RUN_MEMORY_MB`, and `PAPERSTEIN_RUN_WALLCLOCK_SECONDS`. `compute_target_from_env()` gives the same numbers, the accelerator, and the remote flag to the prompt, so the agent decides what is runnable against what the worker will really grant. For SkyPilot the wall-clock number is clamped to a 4-hour hard cap.

### Startup recovery

`recover_interrupted_work` runs in the lifespan after `create_tables` and before the queue starts. It sets every `queued` or `running` run to `failed`, then moves every `running` Project that has `pipeline_started_at` to `failed` with a fixed message. A `running` Project without the stamp (a dev-seed row) is left alone. It assumes one backend per database.

### Agent definition and workspace

`.kiro/agents/paperstein.json` holds the agent's name, description, system prompt, tool allow-list (file read/write/list, shell, and the seven `@paperstein/*` MCP tools), shell command patterns, and a default MCP URL. Kiro discovers workspace agents under `<cwd>/.kiro/agents`, so `provision_workspace` copies the file into the workspace and sets the `paperstein` MCP server URL to the backend's configured endpoint (`PAPERSTEIN_MCP_ENDPOINT`, else the default). This keeps an agent reporting to the backend that launched it. The workspace base is `PAPERSTEIN_WORKSPACE_DIR`; the definition source can be overridden with `PAPERSTEIN_AGENT_DEF`.

## Components and Interfaces

### Authentication

```python
# app/security.py
def hash_password(password: str) -> str: ...              # bcrypt
def verify_password(password: str, password_hash: str) -> bool: ...
def create_access_token(user_id: UUID) -> str: ...         # HS256, 12 hour expiry, sub = user id
def decode_token(token: str) -> UUID | None: ...           # None on any failure
def get_jwt_secret() -> str: ...                           # RuntimeError("JWT_SECRET required") when unset

# app/deps.py
async def get_current_user(...) -> User: ...               # Authorization: Bearer <jwt>; uniform 401
async def require_team_member(team_id, user, ...) -> Membership: ...   # 403 if not a member
async def require_team_leader(team_id, user, ...) -> Membership: ...   # 403 unless leader
```

`POST /api/users` and `POST /api/sessions` are the only unauthenticated routes besides health. Login returns the same `401` for an unknown user and a wrong password.

### AgentRunner

```python
class AgentContext(BaseModel):
    project_id: UUID
    paper_source_ref: str
    agent_token: str
    mount_path: str            # the workspace

class AgentRunner(Protocol):
    async def run(self, ctx: AgentContext) -> AgentResult: ...
```

`AgentResult` is kept as the return type for the seam, but the orchestrator ignores its content. Tests substitute a fake runner that calls the MCP tools or writes rows directly.

### MCP tools (`app/mcp_server.py`)

Every tool takes `agent_token` and `project_id`, authorizes through `authenticate_agent`, opens its own database session, and persists immediately.

| Tool | Effect |
| --- | --- |
| `write_analysis(content)` | Adds an `Analysis_Result` with the given JSON. |
| `set_activity(activity)` | Sets `Project.activity`. Blank is an error. |
| `declare_experiment(name, number, hyperparameters, config_found=True, paper_metrics=None)` | Adds an `Experiment` (with the paper's reported numbers in `paper_metrics`); returns its id. |
| `submit_experiment(experiment_id, variant, setup, run, metrics_path)` | Adds and enqueues a `queued` run with a `RunSpec`; returns its id. The Experiment must belong to the Project. |
| `get_experiment_result(run_id)` | Returns `status`, `metrics`, `log_path`, and `log_tail` (last 20 lines, or null). The run must belong to the Project. |
| `record_fix(category, summary)` | Adds a `Fix_Record`. Summary must be non-empty and at most 500 characters. |
| `write_report(reproduced, not_reproduced, summary, rejected_for_resources=False, rejection_reason=None, repo_url=None)` | Validates `repo_url` (must start with `https://github.com/`), checks the transition is legal, stores `repo_url` on the Project, advances to `completed` or `rejected`, and persists the Report with the given lists. |

The gate (`app/agent_auth.py`) loads the Project, reads the expected token from `project_metadata['agent_token']`, treats a missing or blank token as no match, and compares with `hmac.compare_digest`. It raises a transport-neutral `AgentAuthError` that the route maps to `404`/`403` and the tools map to `ToolError`.

### Internal route

`POST /api/internal/experiments` (`routes/internal.py`) still exists and is registered. It uses the same gate (`X-Agent-Token` header), checks the Experiment belongs to the Project (`403` otherwise), enqueues a run without a `RunSpec`, and returns `202` with the run id. The agent no longer calls it; it is the original HTTP form of `submit_experiment`.

### ExperimentQueue, WorkerPool, ContainerService

```python
class WorkerPool(Protocol):
    async def run_experiment(self, run: ExperimentRun, repo_dir: Path) -> ExperimentOutcome: ...

class ExperimentOutcome(BaseModel):
    metrics: dict[str, float] = {}
    status: RunStatus
    artifact_ref: str | None = None   # path of the per-run log file
    log_tail: str | None = None
    cap_exceeded: bool = False

class ContainerService(Protocol):    # defined, registrable, never implemented or called
    async def build_image(...): ...
    async def run_agent_container(...): ...
    async def run_worker_container(...): ...
    async def teardown(...): ...
```

`ContainerService` is kept because removing it would also remove its provider seam and tests; deleting it is a possible later cleanup.

### Reports

`persist_report(project, session, verdict=None)` is the only Report writer and is idempotent per Project (unique `project_id`). With a `ReportVerdict` (from `write_report`) it stores the agent's lists. Without one (queue breach) it classifies each Experiment that has both a `fixed` and a `baseline` run with `reproduced(...)` at `DEFAULT_RTOL = 0.02`, and omits the others. `rejected_for_resources` is true exactly when the Project is `rejected`. A `failed` Project gets no Report.

### Verification function

```python
# app/pipeline/verify.py
DEFAULT_RTOL = 0.02

def reproduced(metrics_fixed, metrics_baseline, rtol=DEFAULT_RTOL) -> bool:
    # every baseline metric: abs(fixed - baseline) <= rtol * abs(baseline);
    # a baseline metric missing from fixed counts as not reproduced.
```

The verification loop and retry count in the first design do not exist. The agent compares metrics and retries itself.

### Route surface

All routes are under `/api` except `/mcp`. "Auth" means a bearer JWT. The OpenAPI schema is served by FastAPI.

| Method and path | Purpose | Access |
| --- | --- | --- |
| `GET /api/health` | Database-backed health check | none |
| `GET /api/config` | Whether submissions are enabled (`PAPERSTEIN_SUBMISSIONS_ENABLED`) and the reason when not | none |
| `POST /api/users` | Sign up | none |
| `POST /api/sessions` | Log in; returns a JWT | none |
| `GET /api/me`, `PATCH /api/me`, `DELETE /api/me` | Read, rename, or delete the account | auth |
| `PUT /api/me/password` | Change password | auth |
| `GET /api/me/teams`, `GET /api/me/projects` | The acting User's Teams and Projects | auth |
| `POST /api/teams` | Create a Team (caller becomes leader; KB created) | auth |
| `GET /api/teams/{id}` | Read a Team | member |
| `PATCH /api/teams/{id}`, `DELETE /api/teams/{id}` | Rename; delete with cascade | leader |
| `GET /api/teams/{id}/members` | List members | member |
| `POST /api/teams/{id}/members` | Add a member | leader |
| `DELETE /api/teams/{id}/members/{user_id}` | Remove a member (leader: any non-leader; others: only themselves) | member |
| `POST /api/teams/{id}/projects` | Submit a paper; launches the pipeline (`503` when submissions are disabled) | member |
| `GET /api/teams/{id}/projects` | List the Team's Projects | member |
| `GET /api/projects/{id}` | Project detail | member (full); anyone authenticated for public (limited) |
| `PATCH /api/projects/{id}`, `DELETE /api/projects/{id}` | Edit name or visibility; delete with cascade | Team leader |
| `GET /api/projects/{id}/transcript` | Tail of the agent transcript (last 200,000 bytes). | member |
| `GET /api/sessions/{session_id}` | Read an AgentSession | member of its Team |
| `POST /api/teams/{id}/knowledge/papers` | Add a Paper (raw source with optional `title`, or `public_project_id`) | member |
| `POST /api/teams/{id}/knowledge/search` | Semantic search; results carry `node_id`, `paper_id`, `source_ref`, `title`, `score` | member |
| `GET /api/teams/{id}/knowledge` | The Team's KB graph: `nodes` (`node_id`, `paper_id`, `source_ref`, `title`, `project_id`) and `edges` (`id`, `source`, `target`, `relationship`, `weight`) | member |
| `GET /api/feed` | Public Projects (`id`, `name`, `status`, `kb_add_count`, `team_name`, `paper_title`, `created_at`, `repo_url`, plus report counts) ranked by `kb_add_count` | auth |
| `POST /api/internal/experiments` | Legacy per-project experiment enqueue | agent token |
| `/mcp` | MCP tools | agent token |

Error contract: `422` for validation failures, `404` for unknown ids or paths, `400` for malformed ids, `401` for missing or invalid credentials, `403` for access violations and agent-token scope violations, `409` for a taken username.

`GET /api/projects/{id}` returns `id`, `name`, `status`, `visibility`, `can_manage` (true only for the owning team's leader, who may PATCH/DELETE), `repository_reference`, `repo_url`, `fix_records` (when `completed`), `error_message` (when `failed`), `rejection_reason` (when `rejected`), `report`, and, for members only, `activity` and `transcript_path`. It also returns `paper_source_ref`, `analysis`, and `experiments[]` (each with `paper_metrics`, `config_found`, a `reproduced` flag taken from the Report, and its `runs`). The results (everything above except `activity` and `transcript_path`) are readable by any User who may read the Project, so a non-member reading a public Project gets the same results as a member. `activity`, `transcript_path`, and `GET /api/projects/{id}/transcript` stay members-only.

## Data Models

UUID4 primary keys; `created_at` in UTC.

```mermaid
erDiagram
    USER ||--o{ MEMBERSHIP : has
    TEAM ||--o{ MEMBERSHIP : has
    TEAM ||--o{ PROJECT : owns
    TEAM ||--|| KNOWLEDGE_BASE : owns
    PROJECT }o--|| PAPER : about
    PAPER ||--o| REPOSITORY_REFERENCE : references
    PROJECT ||--o| ANALYSIS_RESULT : has
    PROJECT ||--o{ FIX_RECORD : has
    PROJECT ||--o{ AGENT_SESSION : scopes
    PROJECT ||--o{ EXPERIMENT : declares
    EXPERIMENT ||--o{ EXPERIMENT_RUN : executes
    PROJECT ||--o| REPORT : summarizes
    KNOWLEDGE_BASE ||--o{ KB_NODE : contains
    KB_NODE ||--o{ KB_EDGE : relates
    PAPER ||--o{ KB_NODE : represented_by
```

### Literal type aliases

```python
type Role = Literal["leader", "member"]
type Visibility = Literal["public", "private"]
type ProjectStatus = Literal["submitted", "running", "completed", "failed", "rejected"]
type FixCategory = Literal["dependencies", "structure", "documentation", "entry_point", "reproducibility"]
type RunVariant = Literal["baseline", "fixed"]
type RunStatus = Literal["queued", "running", "succeeded", "failed"]
```

### Entities

- **User**: `id`, `name`, `username` (unique), `password_hash`, `created_at`.
- **Team**, **Membership** (`user_id`, `team_id`, `role`): unchanged. One `leader` per Team.
- **Project**: `id`, `name`, `team_id`, `paper_id`, `created_by_user_id`, `visibility` (default `private`), `status`, `repo_url`, `error_message`, `rejection_reason`, `activity`, `transcript_path`, `project_metadata` (JSONB; holds `agent_token` and `pipeline_started_at`), `created_at`.
- **Paper**: `source_ref`, `extracted_metadata`, `repository_reference_id`. **Repository_Reference**: `host_url`, `owner`, `name`.
- **Analysis_Result**: `project_id`, `content` (JSONB). **Fix_Record**: `project_id`, `category`, `summary` (at most 500 characters), `created_at`.
- **AgentSession**: `project_id`, `team_id`, `started_by_user_id`, `started_at`, `agent_metadata` (holds `mount_path`).
- **Experiment**: `project_id`, `name`, `number`, `hyperparameters` (JSONB), `config_found`, `paper_metrics` (JSONB map of metric name to the paper's number, default `{}`).
- **ExperimentRun**: `experiment_id`, `variant`, `status`, `metrics` (JSONB), `artifact_ref` (log file path), `run_spec` (JSONB, nullable), `created_at`, `finished_at`.
- **Report**: `project_id` (unique), `reproduced`, `not_reproduced` (lists of Experiment ids), `repo_url`, `rejected_for_resources`, `rejection_reason`, `summary`, `created_at`.
- **Knowledge_Base** (`team_id` unique), **KB_Node** (`knowledge_base_id`, `paper_id`, pgvector `embedding`), **KB_Edge** (`src_node_id`, `dst_node_id`, `relationship`, `weight`).

### Knowledge Base

The Knowledge Base is a low-priority feature kept thin. Embeddings live in pgvector on `KB_Node.embedding`; relationships live in `KB_Edge`. `EmbeddingService` and `EdgeBuilder` are Protocols, and startup registers a network-free hashing embedder and a semantic edge builder. A Project's Paper is added to its Team's Knowledge Base when the Project is created. `LLM_API_KEY` is read only by an embedding provider that needs it.

A Knowledge Base holds one KB_Node per paper: `add_paper_to_kb` reuses the existing node when a Paper with the same normalized `source_ref` (strip + casefold) is already in the KB, so resubmitting a paper creates a Project but no new node, and a manual duplicate add returns the existing node with `edge_count` 0. A manual add's optional `title` (trimmed, max 500, `source_ref` only) goes to `extracted_metadata["title"]`; a duplicate add fills a missing title but never overwrites one. `kb_add_count` still counts distinct teams. Duplicates that predate this rule are left in place. `write_analysis` stores the analysis `title` into `Paper.extracted_metadata["title"]` when none is set.

`GET /api/teams/{id}/knowledge` returns the graph (`KnowledgeGraphResponse`). `title` is `Paper.extracted_metadata["title"]` when a non-empty string, else null. `project_id` prefers a Project of the requesting Team for the Paper, then a public Project of another Team, else null. Nodes sort case-insensitively by title or `source_ref`. Queries use equality filters only (one per Paper and Paper's Projects).

## Correctness Properties

Each property has a Hypothesis test. Property numbers are unchanged from the first version.

### Property 1: Project status only advances through legal transitions

For any Project and any sequence of advances through `advance_status`, each applied transition is in `LEGAL_TRANSITIONS`. Once a Project is `completed`, `failed`, or `rejected` no further transition is accepted. **Validates: Requirements 2.1, 15.3**

### Property 2: Private access invariant

A User may read a private Project only if they hold a Membership in its Owning_Team. **Validates: Requirements 11.3, 11.4**

### Property 3: Exactly one leader per team

For any Team after creation, exactly one Membership has Role `leader`. **Validates: Requirements 10.1, 10.3**

### Property 4: Home feed is exactly the public projects in rank order

The feed holds exactly the public Projects, ordered by `kb_add_count` descending then `created_at` descending. **Validates: Requirements 20.1 to 20.4**

### Property 5: Reproduced flag matches the per-metric relative-tolerance comparison

`reproduced(fixed, baseline, rtol)` is true if and only if every baseline metric satisfies `abs(fixed - baseline) <= rtol * abs(baseline)`. **Validates: Requirement 14.2**

### Property 6: Persist-and-retrieve round trip; no partial record on failure

After a successful persist an entity is retrievable by its UUID with equal fields; after a failed persist no partial record exists. **Validates: Requirements 1.6, 6.4, 6.5**

### Property 7: Attribution is always set

Every persisted Project has a `created_by_user_id` that references a User, and every AgentSession a `started_by_user_id` that references a User. **Validates: Requirements 9.3, 11.1, 18.1**

### Property 8: Experiments execute serially by default

With the default single consumer, at no instant are two ExperimentRuns `running`. Up to `PAPERSTEIN_PARALLEL_RUNS` runs may be concurrent, only with the SkyPilot worker. **Validates: Requirement 13.3**

## Error Handling

- **Startup.** The lifespan fails on a missing or non-Postgres `DATABASE_URL`, a missing `JWT_SECRET`, an unknown `WORKER_BACKEND`, an invalid `PAPERSTEIN_RUN_*` value, or a database schema that is missing columns (Req 6, 8.2, 21.6).
- **Request validation.** Pydantic rejects bad bodies with `422` before any write.
- **Credentials.** A missing `KIRO_API_KEY` or `GITHUB_TOKEN` fails the Project right after it enters `running`, before a token is minted or the agent runs (Req 2.6).
- **Agent failures.** A budget timeout, a spawn error, or an exit without a report fails the Project with an explanatory `error_message`. Secret values are removed from error messages before they are stored (Req 2.4, 2.5, 2.8).
- **Resource breaches reject.** A run past the wall-clock cap or memory ceiling rejects the Project; it does not fail it (Req 15.2).
- **Late breaches.** A breach reported after the Project is terminal is recorded and does not change the status (Req 15.2).
- **Tool errors.** Bad tokens, cross-project ids, a blank activity, an over-long fix summary, a non-GitHub `repo_url`, and an illegal `write_report` transition all raise a tool error and write nothing.
- **Restarts.** Startup recovery fails in-flight Projects and runs (Req 24).
- **Health.** `GET /api/health` runs `SELECT 1`: `200` when reachable, `503` otherwise.

## Testing Strategy

Stack: pytest, httpx2 over the ASGI transport, pytest-cov at 100%, ruff, pyrefly. Tests need Postgres; CI runs a Postgres service container. The agent runner, worker pool, embedding service, and edge builder are replaced with fakes through the provider seam. The `SkyClient` is faked for the SkyPilot pool. Two checks are opt-in and outside CI: a `live` smoke test against a real Slurm cluster, and running the real Kiro CLI end to end (see `.kiro/specs/skypilot-slurm/results.md` for the verified run).

Property tests (Hypothesis, at least 100 examples each) cover the eight properties above. Example tests cover startup failures, validation errors, access rules, the MCP tools (including cross-project and bad-token cases), the queue (breach, timeout, late breach, consumer survival), recovery (including the unlaunched-project exception), the workspace and prompt rendering, and an end-to-end CPU run over the real `SubprocessWorkerPool`.
