# Design Document

## Overview

Paperstein's backend is a Python 3.14 / FastAPI service that takes an academic paper (and optionally its code repository), hands it to an autonomous coding agent that reads the paper, acquires a repository, and fixes it up, then reproduces the paper's experiments and verifies that the fixed code still reproduces the original results within tolerance. The output is a cleaned-up repository plus a persisted **Report** describing what reproduced, what did not, and whether the paper had to be rejected for lack of compute resources.

The ownership and access boundary is the **Team**; the actor is the **User**. The former "Job" concept is folded into the **Project** — the per-paper unit of work that carries the lifecycle state machine. This document designs the persistent data model, the `/api/*` HTTP surface, and — the heart of the system — the **Project pipeline**: a DAG with two concurrent tracks (experiment baseline runs and agentic code fixup) that join at a verification gate.

Key design decisions resolved for this hackathon-scale build:

- **One flat `ProjectStatus` Literal** (`submitted → analyzing → forking → fixing → verifying → completed`/`failed`/`rejected`). Pipeline internals (verify-loop retries, per-experiment runs) are *not* folded into this type. They live in dedicated entities (`Experiment`, `ExperimentRun`) or stay in-memory (retry iterations). (Refs Req 1–5.)
- **The coding agent owns all paper analysis and all repository/git work.** There is **no** separate LLM service and **no** separate repo service. The agent (Kiro CLI headless, behind the `AgentRunner` seam) reads the paper and produces the `AnalysisResult` as its first step, then acquires a repository via the `gh` CLI and `git` *inside its container* (clone the linked repo; or search online and clone; or scaffold a brand-new repo; or, if the source is private, create a new private repo and copy files over). The backend never forks/clones/commits/pushes — it only persists the records the agent reports back.
- **`rejected` is a distinct terminal status** meaning the reproduction is possible in principle but cannot run on this CPU-only, resource-constrained demo deployment (needs a GPU, too much memory, or too much wall-clock time). It is *not* `failed` (an error) — it is a capability gap, carrying a `rejection_reason`. (Explicit scope decision.)
- **Fixed value sets are `Literal` type aliases, not enums** (per `python-standards`): `Role`, `Visibility`, `ProjectStatus`, `FixCategory`, `RunVariant`, `RunStatus` are all `type X = Literal[...]`. SQLModel columns persist them as plain strings, validated at the Pydantic layer (optionally a DB check constraint).
- **No project forking / reuse.** There is no `source_project_id`, no `fork_count`, and no reuse endpoint. What a user does with a *public* project is: add its Paper into their own team's Knowledge Base, and view the cleaned codebase via the repo URL.
- **Postgres everywhere** via `DATABASE_URL` (SQLModel ORM). pgvector holds Paper embeddings for the Knowledge Base; a plain edges table holds KB relationships. No SQLite, no file fallback. (Req 6, 14.)
- **No durability.** The pipeline orchestrator is an `asyncio` task set inside the backend process and the experiment queue is in-process. If the backend dies mid-run, the run is lost — acceptable for the demo. (Explicit scope decision.)
- **Single agent chain** does analyze (paper → `AnalysisResult`) → acquire repo → submit experiments → fix (Req 2–4); a **second verification loop** compares reproduced metrics to baseline per metric within relative tolerance. The agent runtime is **Kiro CLI headless mode** behind a thin typed `AgentRunner` seam and authenticates with `KIRO_API_KEY`.
- **Two independent, configurable wall-clock caps, both defaulting to 1 hour (3600s).** The **agent-pipeline budget** is one end-to-end budget covering the whole agent chain (analysis + repo acquisition + fixup together); exceeding it moves the Project to `failed` (timeout). This single budget replaces any notion of separate per-stage agent timeouts or a separate per-call provider timeout. The **per-experiment wall-clock cap** separately bounds each `ExperimentRun` (alongside the memory ceiling); exceeding it moves the Project to `rejected` (capability gap). The two caps are independent and separately configurable. (Req 2.4, 13.4, 15.2.)
- **Flat containers** (no Docker-in-Docker): the backend drives the host Docker socket to build images and run one agent container per project and one worker container per experiment run. Each experiment run is bounded by a configurable per-experiment wall-clock cap (default 1 hour, configurable) and memory ceiling; exceeding either rejects the Project.
- **The Home feed ranks public Projects by KB-add count** — how many distinct teams have added the project's Paper to their Knowledge Base — descending, with `created_at` descending as the tiebreaker.
- **UUID4 primary keys** everywhere (ids in URLs are not guessable) with `created_at` UTC timestamps for recency ordering. (Req 6.6, 6.7, 15.3.)
- **Explicit team scope in the path** for team-owned resources (`/api/teams/{team_id}/...`); public reads are unscoped. The acting User is resolved from the opaque auth reference via an injectable dependency with a demo stub. (Req 9, 11, 14.)

### Research notes informing the design

- **Kiro CLI headless mode** runs the CLI non-interactively for automation: you authenticate with an API key supplied via an environment variable, pass a prompt, and it executes end-to-end with the same tools and agents as interactive mode ([Kiro — Headless mode](https://kiro.dev/docs/cli/headless/), [Kiro blog — introducing headless mode](https://kiro.dev/blog/introducing-headless-mode/)). Content was rephrased for compliance with licensing restrictions.
- Kiro CLI loads **JSON agent profiles** that declare MCP servers and a capability-based **permissions** block (match patterns with explicit effects, where `deny` overrides `ask` overrides `allow`) governing tools such as file read/write and shell execution ([Kiro — Agent config](https://kiro.dev/docs/cli/v3/agent-config/), [Kiro — Permissions](https://kiro.dev/docs/permissions/)). In non-interactive runs, tools can be pre-approved ([Kiro — Permissions migration](https://kiro.dev/docs/cli/v3/permissions/)). Content was rephrased for compliance with licensing restrictions.
- This confirms the chosen runtime: the backend writes a per-project agent config JSON (MCP tool for experiment submission, fs/exec permissions scoped to the mounted fork), then launches `kiro` headless with a prompt. We deliberately **avoid ACP** (an editor↔agent stdio protocol) because the backend — not an editor — is the orchestrator, so ACP is heavier than needed. Kiro CLI sits behind an `AgentRunner` interface so the implementation is swappable; `KiroCliAgentRunner` is the only impl for the hackathon.

## Architecture

### System context

The backend is the orchestrator. It owns Postgres, drives the host Docker socket, and persists the records the agent reports back. The **coding agent owns all paper analysis and all GitHub/git work** — it runs `gh` and `git` *inside its container* and reports results back. The only external provider the backend brokers directly is the KB's `EmbeddingService`. Agent containers never touch Docker; they submit experiments back to the backend through a per-project-scoped MCP tool.

```mermaid
flowchart TB
    client["API_Client (frontend)"] -->|/api/*| api["FastAPI app (app/main.py)"]

    subgraph backend["Backend process (single node)"]
        api --> routes["Routes (app/routes/*)"]
        routes --> svc["Domain services"]
        svc --> db[("Postgres + pgvector")]
        svc --> orch["PipelineOrchestrator (asyncio task set)"]
        orch --> queue["ExperimentQueue (in-process, serialized)"]
        orch --> agentrunner["AgentRunner (KiroCli)"]
        queue --> workerpool["WorkerPool"]
        agentrunner --> container["ContainerService"]
        workerpool --> container
        svc --> embed["EmbeddingService (KB only)"]
    end

    container -->|host Docker socket| docker["Docker Engine"]
    docker --> agentc["Agent container (KIRO_API_KEY, GITHUB_TOKEN)"]
    docker --> workerc["Worker container (one experiment,<br/>wall-clock + memory caps)"]
    agentc -->|MCP submit_experiment (per-project token)| api
    agentc -->|gh + git, inside container| github["GitHub"]
    embed --> provider["Embedding provider"]
```

### Module layout

Follows the steering structure (`backend/app/`):

| Path | Responsibility |
| --- | --- |
| `app/main.py` | App factory, lifespan (startup `DATABASE_URL` validation), router registration. |
| `app/db.py` | Async engine/session from `DATABASE_URL`, session dependency, pgvector setup. |
| `app/models.py` | All SQLModel entities + `Literal` type aliases for fixed value sets. |
| `app/deps.py` | DI: DB session, current-User resolver (demo stub), team-membership guard. |
| `app/routes/` | Routers grouped by concern: `health.py`, `projects.py`, `teams.py`, `sessions.py`, `knowledge.py`, `feed.py`, `internal.py` (MCP callback). |
| `app/embeddings.py` | `EmbeddingService` interface + provider impl (KB only). |
| `app/pipeline/orchestrator.py` | `PipelineOrchestrator`: drives one Project through the DAG. |
| `app/pipeline/queue.py` | `ExperimentQueue` (in-process, strictly serialized). |
| `app/pipeline/agent.py` | `AgentRunner` interface + `KiroCliAgentRunner`. |
| `app/pipeline/containers.py` | `ContainerService` + `WorkerPool` (Docker). |
| `app/pipeline/verify.py` | Verification loop: compare fixed vs baseline metrics within per-metric relative tolerance (`rtol`). |

### The Project pipeline (the heart)

A Project runs a DAG with two concurrent tracks that join at a verification gate. The flat `ProjectStatus` Literal tracks only coarse lifecycle; the fan-out/fan-in and retry iterations are internal to the running orchestrator.

```mermaid
flowchart TD
    start([submitted]) --> analyze["analyzing:<br/>agent step 1 — read paper,<br/>produce AnalysisResult,<br/>extract experiments + hyperparameters"]
    analyze --> gpu{Needs GPU / too heavy<br/>for demo deployment?}
    gpu -- yes --> rejected([rejected])

    gpu -- no --> acquire["forking:<br/>agent repo-acquisition step (gh + git in container):<br/>clone linked repo / search + clone /<br/>scaffold new / copy private → new private repo"]
    acquire --> map["map each experiment<br/>to a repo config (config_found?)"]

    map --> trackA["Track A: enqueue baseline runs<br/>for config_found experiments<br/>(acquired code, serialized,<br/>wall-clock + memory caps)"]
    map --> trackB["Track B (fixing):<br/>agentic fixup loop<br/>(deps, uv/pixi, ruff, pyrefly,<br/>perf, config.py, experiments.py)"]

    trackA --> gate
    trackB --> gate

    gate["verifying: re-run SMALLER experiments<br/>on fixed code; compare each metric<br/>to baseline within relative tolerance"]
    gate --> ok{All metrics within rtol?}
    ok -- no, retries left --> fixbug["agent fixes introduced bug,<br/>re-run (bounded retries)"]
    fixbug --> gate
    ok -- yes, or retries exhausted --> report["completed:<br/>persist Report<br/>(reproduced vs not, repo handoff)"]
    report --> done([completed])

    analyze -. error/timeout .-> failed([failed])
    acquire -. error / missing GITHUB_TOKEN .-> failed
    trackB -. error/timeout .-> failed
    gate -. unrecoverable .-> failed
    trackA -. run exceeds wall-clock / memory cap .-> rejected
```

Notes:

- **Status mapping.** `analyzing` covers agent step 1 (reading the paper and producing the `AnalysisResult`). `forking` is the agent's repo-acquisition step (clone / search+clone / scaffold / copy-to-new-private), performed by the agent via `gh` + `git` inside its container — the backend only persists the resulting records (Req 3). `fixing` covers the whole fan-out: baseline runs (Track A) *and* the agentic fixup (Track B) run concurrently under `fixing`. `verifying` is the gate + bounded retry loop. Terminal states are `completed`, `failed`, and `rejected`.
- **Agent-pipeline budget.** The entire agent chain (`analyzing` + `forking` + Track B fixup) runs under a single end-to-end wall-clock budget (default 1 hour, configurable); if the agent's end-to-end run exceeds it, the Project moves to `failed` (timeout). There are no separate per-stage agent timeouts — the `error/timeout` edges out of the agent stages below all represent this one end-to-end budget being exceeded (or an agent error).
- **`rejected` transitions.** Reachable from `analyzing` when the agent determines the experiments require a GPU or are otherwise too heavy for this demo deployment, and from the experiment-run phase when a worker exceeds the configured per-experiment wall-clock cap (default 1 hour, configurable) or memory ceiling. `rejected` means "possible in principle, not on this hardware" and carries a `rejection_reason`; it is distinct from `failed`. This per-experiment cap is independent of the agent-pipeline budget.
- **Retry iterations are not persisted.** The verify loop counts in memory; each re-run still produces an `ExperimentRun` (variant `fixed`) so the comparison is auditable, but the *loop iteration number* is not its own record.
- **No-repo-linked path.** When the paper links no repository, the agent's acquisition step searches online for one and clones it if found; otherwise it scaffolds a brand-new repo. Both stay inside the `forking` status and then continue through the normal tracks.

### State machine (persisted `Project_Status`)

```mermaid
stateDiagram-v2
    [*] --> submitted
    submitted --> analyzing
    analyzing --> forking
    analyzing --> failed
    analyzing --> rejected
    forking --> fixing
    forking --> failed
    fixing --> verifying
    fixing --> failed
    fixing --> rejected
    verifying --> completed
    verifying --> failed
    completed --> [*]
    failed --> [*]
    rejected --> [*]
```

`completed`, `failed`, and `rejected` are all absorbing terminal states. `rejected` is reachable from `analyzing` (the agent finds the experiments need a GPU / are too heavy for the demo deployment) and from `fixing` (a baseline experiment run exceeds the configured per-experiment wall-clock cap, default 1 hour / configurable, or the memory ceiling). It records a `rejection_reason` describing the capability gap rather than an error. A `failed` from the agent stages instead means the single end-to-end agent-pipeline budget (default 1 hour, configurable) was exceeded or the agent errored.

### Agent + execution model

```mermaid
sequenceDiagram
    participant O as PipelineOrchestrator
    participant C as ContainerService
    participant A as Agent container (Kiro CLI headless)
    participant API as Backend /api/internal
    participant Q as ExperimentQueue
    participant W as WorkerPool

    O->>O: mint per-project agent token
    O->>C: build image, run agent container (agent config JSON,<br/>KIRO_API_KEY, GITHUB_TOKEN, per-project token)
    C->>A: kiro --no-interactive --prompt ... (KIRO_API_KEY)
    A->>A: step 1 — read paper → AnalysisResult
    A->>A: step 2 — acquire repo via gh + git<br/>(clone / search+clone / scaffold / copy→new private)
    A->>A: step 3 — fixup code in container
    A->>API: MCP submit_experiment(exp) [per-project token;<br/>only experiments declared for THIS project]
    API->>Q: enqueue(ExperimentRun)
    loop one at a time (wall-clock + memory caps)
        Q->>W: dequeue -> run worker container
        W->>C: run worker container (one experiment)
        C-->>W: stdout + artifacts + metrics
        W->>API: persist ExperimentRun result<br/>(or reject project if cap exceeded)
    end
    A-->>O: agent finished (AnalysisResult, repo URL, fix records)
    O->>O: verification loop (verify.py, per-metric rtol)
    O->>API: persist Report
```

- **Serialized experiments.** The `ExperimentQueue` runs exactly one `ExperimentRun` at a time on the single CPU-only node, avoiding CPU thrashing. Agent fixup (Track B) may overlap with experiments *waiting* in the queue, but experiment *execution* is strictly one-at-a-time (Property 8).
- **Resource caps.** Each worker container runs under a configurable per-experiment wall-clock cap and memory ceiling (defaults: 1 hour wall-clock (configurable), a configurable memory ceiling). Exceeding either moves the Project to `rejected` with a `rejection_reason`, not `failed`. This per-experiment cap is independent of the end-to-end agent-pipeline budget.
- **Deployment-dependent workers.** `WorkerPool` is an interface; the default `LocalDockerWorkerPool` runs worker containers on the same node. The seam allows remote workers later without touching the orchestrator. Not built now.
- **Flat containers.** `ContainerService` wraps the host Docker socket: build image, run agent container, run worker container, capture stdout/artifacts, tear down. The agent container has **no** Docker access; it does its own `gh`/`git` work internally and submits experiments only through the per-project-scoped MCP tool.

## Components and Interfaces

All service interfaces are typed Protocols so tests can substitute fakes (Req 8.3, 8.4). Async throughout (FastAPI + async SQLModel sessions).

### Current-User resolution and team scope

```python
# app/deps.py
async def get_current_user(
    auth_reference: str = Header(..., alias="X-Auth-Reference"),
    session: AsyncSession = Depends(get_session),
) -> User: ...
# Demo stub: maps the opaque reference to a seeded User; real auth is a future extension (Req 9.2).

async def require_team_member(team_id: UUID, user: User = Depends(get_current_user), ...) -> Membership:
    # 403 if the user holds no Membership in team_id (Req 11.3, 11.5, 14.6).

async def require_team_leader(team_id: UUID, ...) -> Membership:
    # 403 unless the acting Membership has Role.leader (Req 10.4).
```

Team-scoped resources live under `/api/teams/{team_id}/...` and pass through `require_team_member`/`require_team_leader`. Public reads (`/api/feed`, public project GET) resolve the user but do not require membership (Req 11.4, 15).

There is **no** `LLMService` and **no** `RepoService`. Paper analysis and all repository/git work are the agent's responsibility, performed inside the agent container (see `AgentRunner` below). The only model/provider seam the backend holds is the KB's `EmbeddingService`.

### AgentRunner

```python
class AgentResult(BaseModel):
    analysis: AnalysisResultInput          # step 1 — agent reads the paper
    repo_url: str                          # step 2 — acquired/created repo URL
    repository_reference: RepositoryReferenceInput | None  # the source repo it acted on, if any
    experiments: list[ExperimentSpec]      # extracted from the analysis
    fix_records: list[FixRecordInput]      # reported by the agent (Req 4)
    rejection_reason: str | None = None    # set when the agent judges the paper needs a GPU / too heavy
    error: str | None = None

class AgentRunner(Protocol):
    async def run(self, ctx: AgentContext) -> AgentResult: ...

class KiroCliAgentRunner:
    # 1. ContainerService builds image + runs the agent container.
    # 2. Writes agent config JSON: MCP server exposing submit_experiment
    #    (per-project token), plus fs_read/fs_write/execute_bash so the agent can
    #    run `gh` and `git` on a working directory inside the container.
    # 3. Launches Kiro CLI headless (--no-interactive, prompt, KIRO_API_KEY),
    #    with GITHUB_TOKEN available for `gh`.
    # 4. Parses structured agent output into AgentResult.
```

The agent does everything the paper needs, in order, inside the container:

1. **Analyze the paper** and produce the `AnalysisResult` (this replaces any separate LLM call). If it determines the experiments require a GPU or are otherwise too heavy for the demo deployment, it returns a `rejection_reason` and the orchestrator moves the Project to `rejected`.
2. **Acquire a repository** via `gh` + `git`, following a decision tree: (a) if the paper links a repo, clone it; (b) if no repo is linked, search online for one and clone it if found; (c) if none exists, create a new repo and scaffold code; (d) if the source repo is private, create a **new private** repo and copy the files over. It reports the resulting repo URL.
3. **Fix up the code** in the container and report each change.

The whole agent chain (steps 1–3 together) runs under a **single end-to-end agent-pipeline wall-clock budget** (default 1 hour / 3600s, configurable); there is no separate per-stage or per-call timeout. If the agent's end-to-end run exceeds this budget, the orchestrator moves the Project to `failed` with a timeout `error_message`. This budget is independent of the per-experiment wall-clock cap applied to `ExperimentRun`s.

`AgentContext` carries the Project id, the paper source ref, the per-project MCP token, and the mount/working path. The agent **authenticates with `KIRO_API_KEY`** and uses **`GITHUB_TOKEN`** for all `gh`/`git` operations inside the container; if `KIRO_API_KEY` is absent/empty when the pipeline starts, the Project fails before the agent is invoked, and if `GITHUB_TOKEN` is absent/empty the repo-acquisition step fails the Project. The backend never forks/clones/commits/pushes; it persists the records the agent reports: the `AnalysisResult`, the repo URL on the Project, a `RepositoryReference` for any source repo, and each `FixRecord` with a category in `{dependencies, structure, documentation, entry_point, reproducibility}` and a ≤500-char summary (Req 4.3).

### ExperimentQueue + WorkerPool + ContainerService

```python
class ExperimentQueue:
    async def enqueue(self, run_id: UUID) -> None: ...
    # internal: a single consumer task pulls one run at a time (asyncio.Queue + lock).

class WorkerPool(Protocol):
    async def run_experiment(self, run: ExperimentRun, repo_dir: Path) -> ExperimentOutcome: ...

class ContainerService(Protocol):
    async def build_image(self, context_dir: Path, tag: str) -> str: ...
    async def run_agent_container(self, image: str, mount: Path, config: Path) -> AgentResult: ...
    async def run_worker_container(self, image: str, cmd: list[str], mount: Path) -> ExperimentOutcome: ...
    async def teardown(self, container_id: str) -> None: ...
```

`ExperimentOutcome` carries the captured metric, exit status, and an stdout/artifact reference (stored path or object key).

### PipelineOrchestrator

```python
class PipelineOrchestrator:
    async def run(self, project_id: UUID) -> None:
        # drives analyzing -> forking -> fixing (fan-out A+B) -> verifying -> completed/failed,
        # persisting each Project_Status transition (Req 2.1, 3.1, 4.1) via allowed transitions only.
```

Launched as a background `asyncio` task at submission time. All transitions go through a single `advance_status(project, target)` helper that asserts the target is a legal successor (Property 1).

### Verification loop

```python
# app/pipeline/verify.py
DEFAULT_RTOL: float = 0.02  # configurable relative tolerance

def reproduced(
    metrics_fixed: dict[str, float],
    metrics_baseline: dict[str, float],
    rtol: float = DEFAULT_RTOL,
) -> bool:
    # An experiment reproduces IFF every compared metric is within relative
    # tolerance of its baseline: abs(fixed - baseline) <= rtol * abs(baseline).
    return all(
        abs(metrics_fixed[name] - baseline) <= rtol * abs(baseline)
        for name, baseline in metrics_baseline.items()
    )
```

An `ExperimentRun` captures **multiple named metrics** (`metrics: dict[str, float]`), not a single value. Verification runs after baseline runs finish and fixup is complete: it re-runs the smaller experiments on the fixed code (producing `fixed`-variant `ExperimentRun`s), and compares each fixed metric to its `baseline` counterpart using a **relative** tolerance (`rtol`, default `0.02`, configurable). An experiment is marked **reproduced iff all** of its compared metrics are within `rtol`. On mismatch the loop lets the agent fix the introduced bug, bounded by a max retry count (Property 6).

### Route surface (all under `/api/`)

| Method & path | Purpose | Access | Key refs |
| --- | --- | --- | --- |
| `GET /api/health` | DB-backed health check | public | Req 7.4, 7.5 |
| `GET /api/openapi.json` | Machine-readable OpenAPI schema | public | Req 7.3 |
| `POST /api/teams/{team_id}/projects` | Submit a paper → create Project (`201`) | member | Req 1, 11.1 |
| `GET /api/projects/{project_id}` | Get Project (status, repo URL, fix records, error, rejection reason, report) | member or public project | Req 5, 11.3, 11.4 |
| `GET /api/teams/{team_id}/projects` | List team's Projects | member | Req 5.7 |
| `GET /api/sessions/{session_id}` | Read an AgentSession | member of session's team | Req 13.3 |
| `POST /api/teams/{team_id}/knowledge/search` | KB semantic search | member (`403` otherwise) | Req 14.5, 14.6 |
| `POST /api/teams/{team_id}/knowledge/papers` | Add a Paper to the KB — accepts either a raw paper source or a `public_project_id` reference (adds that public Project's Paper) | member | Req 14.3 |
| `GET /api/feed` | Home feed of public Projects, ranked by KB-add count | public | Req 15 |
| `POST /api/internal/experiments` | MCP callback: agent enqueues an experiment run | per-project agent token | execution model |

The internal experiments route is **scoped per project**: the agent token is minted when that project's agent container is launched, carries the project id, and `POST /api/internal/experiments` may only enqueue experiments **already declared for that specific project** — never arbitrary commands and never another project's experiments. A token/project mismatch or a reference to an undeclared experiment is rejected (`403`).

Error contract: `422` on malformed JSON / validation failure with no partial state (Req 1.4, 1.5, 7.2); `404` on unknown route or unknown id (Req 5.5, 7.6); `400` on malformed id (Req 5.6); `403` on access violations (Req 11.3, 11.5, 14.6) and on per-project agent-token scope violations.

## Data Models

UUID4 primary keys across all entities; `created_at` stored as UTC `datetime` with ≥1s precision (Req 6.6, 6.7). Fixed value sets are `Literal` type aliases validated at the Pydantic layer and persisted as plain strings (optionally guarded by a DB check constraint) — **no** `Enum` subclasses (per `python-standards`). Embeddings use pgvector `Vector` columns.

```mermaid
erDiagram
    USER ||--o{ MEMBERSHIP : has
    TEAM ||--o{ MEMBERSHIP : has
    TEAM ||--o{ PROJECT : owns
    TEAM ||--|| KNOWLEDGE_BASE : owns
    PROJECT ||--|| PAPER : about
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
from typing import Literal

type Role = Literal["leader", "member"]
type Visibility = Literal["public", "private"]
type ProjectStatus = Literal[
    "submitted", "analyzing", "forking", "fixing", "verifying",
    "completed", "failed", "rejected",
]
type FixCategory = Literal[
    "dependencies", "structure", "documentation", "entry_point", "reproducibility",
]
type RunVariant = Literal["baseline", "fixed"]
type RunStatus = Literal["queued", "running", "succeeded", "failed"]
```

SQLModel table columns store these as `str`; request/response models type them as the alias so FastAPI validates values at the edge and pyrefly narrows them precisely. A DB check constraint may optionally pin the allowed strings.

Legal `ProjectStatus` transitions (the only edges `advance_status` permits):
`submitted→{analyzing,failed}`, `analyzing→{forking,failed,rejected}`, `forking→{fixing,failed}`, `fixing→{verifying,failed,rejected}`, `verifying→{completed,failed}`; `completed`, `failed`, and `rejected` are absorbing.

### Existing entities (from requirements)

- **User** — `id: UUID` (= `uid`), `name`, `auth_reference` (opaque, Req 9.2), `created_at`. Many Memberships (Req 9.4).
- **Team** — `id`, `name`, `created_at`. Owns Projects and exactly one Knowledge_Base (Req 10.1, 14.1).
- **Membership** — `id`, `user_id`, `team_id`, `role: Role`. Unique on `(user_id, team_id)`. Exactly one `leader` per Team (Req 10.2, 10.3, Property 3).
- **Project** — `id`, `name`, `team_id` (Owning_Team), `paper_id`, `created_by_user_id` (Req 11.1), `visibility: Visibility` (default `private`, Req 11.2), `status: ProjectStatus` (stored as `str`), `repo_url: str | None` (the acquired/created repo the agent reports), `error_message: str | None` (set on `failed`), `rejection_reason: str | None` (set on `rejected` — the capability gap, e.g. "needs GPU", "exceeded wall-clock cap"), `metadata: dict (JSONB)`, `created_at` (Req 6.7).
- **Paper** — `id`, `source_ref` (1–2048 chars, Req 1.1), `extracted_metadata: dict (JSONB)`, `repository_reference_id: UUID | None`.
- **Repository_Reference** — `id`, `host_url`, `owner`, `name`. URL must match `https://github.com/{owner}/{name}` (Req 1.5).
- **Analysis_Result** — `id`, `project_id`, `content: dict (JSONB)` conforming to the analysis schema (Req 2.3, 8.5).
- **Fix_Record** — `id`, `project_id`, `category: FixCategory` (stored as `str`), `summary: str` (non-empty, ≤500 chars), `created_at`. Reported by the agent (Req 4.3).
- **AgentSession** — `id` (= `session_id`), `project_id`, `team_id`, `started_by_user_id`, `started_at` (UTC), `agent_metadata: dict (JSONB)` — the coding-agent run metadata, e.g. the Kiro CLI session details (Req 13).
- **Knowledge_Base** — `id`, `team_id` (unique: one per team, Req 14.1).
- **KB_Node** — `id`, `knowledge_base_id`, `paper_id`, `embedding: Vector` (pgvector, Req 14.2, 14.3, 14.5). A node referencing a public Project's Paper is how a team "adds" that paper to its KB; counting distinct teams whose KB holds a given paper yields that project's `kb_add_count`.
- **KB_Edge** — `id`, `knowledge_base_id`, `src_node_id`, `dst_node_id`, `relationship: str` (`"author" | "keyword" | "semantic"`), `weight: float | None` (Req 14.4). Produced by the edge-builder seam (see below).

### New entities (introduced by this design)

- **Experiment** — `id`, `project_id`, `name`/`number`, `hyperparameters: dict (JSONB)`, `config_found: bool` (whether a matching repo config was located). One per paper-declared experiment.
- **ExperimentRun** — `id`, `experiment_id`, `variant: RunVariant` (stored as `str`; `baseline` = acquired code, `fixed` = reproduced code), `metrics: dict[str, float]` (JSONB — multiple named metrics per run), `status: RunStatus` (stored as `str`), `artifact_ref: str | None` (stdout/artifact pointer), `created_at`, `finished_at: datetime | None`. During verification, each `fixed` run's metrics are compared per name to its `baseline` counterpart within relative tolerance `rtol` (Property 6).
- **Report** — `id`, `project_id` (unique), `reproduced: list[experiment_id]`, `not_reproduced: list[experiment_id]` (derived from per-metric `ExperimentRun` comparisons), `repo_url`, `rejected_for_resources: bool` + `rejection_reason: str | None` (so a Report can state the paper was rejected for lack of compute), `summary: str`, `created_at`. Persisted per Project, retrievable via `/api/*` (Property 7).

### Knowledge Base storage decision

> **The Knowledge Base is LOW PRIORITY for the hackathon.** Keep the implementation thin; the pipeline is the priority. The seams below exist so it can be fleshed out later without reshaping the schema.

The KB stays in Postgres to avoid a second datastore for a hackathon: **pgvector** holds Paper embeddings on `KB_Node.embedding` for semantic search / RAG (Req 14.5), and a plain `KB_Edge` table holds relationships (Req 14.4). Two thin seams drive it:

```python
class EmbeddingService(Protocol):
    async def embed(self, text: str) -> list[float]: ...   # provider/model from env

class EdgeBuilder(Protocol):
    # Connect papers by one or more signals: authors, keywords, and/or semantic
    # embeddings (possibly all three). Returns candidate edges above threshold.
    async def candidate_edges(
        self, node: KBNode, existing: list[KBNode],
    ) -> list[KBEdge]: ...
```

- **EmbeddingService** is the embeddings seam: provider/model are read from env. `LLM_API_KEY` is only relevant here — it is the key the embedding provider may need, and it may be unused if the chosen provider needs none. It is **not** used anywhere else in the system (the coding agent uses `KIRO_API_KEY`, not `LLM_API_KEY`).
- **EdgeBuilder** is the relationship seam. It can connect papers by **authors**, **keywords**, and/or **semantic embeddings** (any combination), each producing `KB_Edge` rows tagged with the matching `relationship` (`"author" | "keyword" | "semantic"`). **When:** edges are computed at the moment a paper is added to a KB — the new `KB_Node` is matched against the existing nodes via the configured signals, and only candidate edges above threshold (semantic) or matching (author/keyword) are persisted. For the hackathon a single thin implementation covering one or more signals is sufficient.

## Correctness Properties

*A property is a characteristic or behavior that should hold true across all valid executions of a system — essentially, a formal statement about what the system should do. Properties serve as the bridge between human-readable specifications and machine-verifiable correctness guarantees.*

### Property 1: Project status only advances through legal transitions

*For any* Project and *any* sequence of status advances applied through the orchestrator, each applied transition is a member of the legal transition set, and once the Project reaches `completed`, `failed`, or `rejected` no further transition is accepted.

**Validates: Requirements 2.1, 3.1, 4.1, 4.4, 4.7**

### Property 2: Private access invariant

*For any* Project and *any* User, the User may read or modify the Project if and only if the Project is `public` (read only) or the User holds a Membership in the Project's Owning_Team; a private Project is never readable or modifiable by a non-member.

**Validates: Requirements 11.3, 11.4, 11.5**

### Property 3: Exactly one leader per team

*For any* Team at any point after creation, there is exactly one Membership with Role `leader` for that Team.

**Validates: Requirements 10.1, 10.3**

### Property 4: Home feed is exactly the public projects in rank order

*For any* set of persisted Projects, the Home_Feed contains exactly those with Visibility `public`, contains no private Project, and is ordered by `kb_add_count` (the number of distinct teams that have added the project's Paper to their Knowledge_Base) descending, with `created_at` descending as the tiebreaker.

**Validates: Requirements 15.1, 15.2, 15.3, 15.4**

### Property 5: Reproduced flag matches the per-metric relative-tolerance comparison

*For any* pair of compared metric maps (fixed vs baseline) and *any* non-negative relative tolerance `rtol`, an experiment is marked reproduced if and only if **every** metric satisfies `abs(fixed - baseline) <= rtol * abs(baseline)`. This per-metric relative comparison is what lets a Project reach `completed` after fixing/verifying rather than requiring exact metric matches.

**Validates: Requirements 4.4**

### Property 6: Persist-and-retrieve round trip; no partial record on failure

*For any* persistable entity, after a successful persist the entity is retrievable by its UUID with equal field values; and *for any* persist that fails, no partial record for that entity exists in the Database.

**Validates: Requirements 6.4, 6.5, 1.6**

### Property 7: Attribution is always set

*For any* persisted Project, `created_by_user_id` references an existing User; and *for any* persisted AgentSession, `started_by_user_id` references an existing User.

**Validates: Requirements 9.3, 11.1, 13.1**

### Property 8: Experiments execute strictly sequentially

*For any* set of enqueued ExperimentRuns, at no instant are two ExperimentRuns in the `running` status simultaneously.

**Validates: Requirements 4.1, 4.2**

> Property reflection: candidate properties for individual error paths (Req 2.4/2.5/3.4/3.5 all leading to `failed`) were consolidated into Property 1 (every path that fails lands in the absorbing `failed` state through a legal transition, as do capability-gap paths into `rejected`). The former reuse/fork-count property was removed entirely along with the forking/reuse mechanic. A separate "home feed excludes private" property is subsumed by Property 4. Each remaining property validates a distinct behavior.

## Error Handling

- **Startup validation (Req 6.1–6.3).** The app lifespan reads `DATABASE_URL`; if unset/empty it fails to start reporting `DATABASE_URL required`; if it does not begin with `postgresql://` it fails to start reporting that a Postgres connection string is required.
- **Request validation (Req 1.4, 1.5, 7.2).** Pydantic/SQLModel request models reject malformed JSON and invalid fields with `422` and no DB writes. Repository URLs are validated against `https://github.com/{owner}/{name}` before any Project is created.
- **Identifier handling (Req 5.5, 5.6, 7.6).** Malformed UUID path params → `400`; well-formed but unknown ids and undefined `/api/` paths → `404`, leaving the DB unmodified.
- **Access violations (Req 11.3/11.5, 14.6, 13.3).** Membership/leader guards raise `403` before any side effect.
- **Credential preconditions.** If `KIRO_API_KEY` is absent/empty when the pipeline starts, the Project transitions to `failed` before the agent container is launched. If `GITHUB_TOKEN` is absent/empty, the agent's repo-acquisition step fails and the Project transitions to `failed`. `LLM_API_KEY` is only consulted by the KB `EmbeddingService` and may be unused depending on the provider; it is never a pipeline precondition.
- **Pipeline failures vs rejections (Req 2.4–2.6, 3.4–3.6, 4.6–4.7).** The whole agent chain runs under a single end-to-end **agent-pipeline wall-clock budget** (default 1 hour / 3600s, configurable) covering analysis, repo acquisition, and fixup together — not per-stage timeouts. On exceeding that budget, agent error, malformed result, or missing credential, the orchestrator transitions the Project to `failed` via `advance_status`, persists a descriptive `error_message`, and — for fixing — retains already-persisted Fix_Records (Req 4.7). No partial `Analysis_Result` is persisted on malformed agent output (Req 2.5). **Rejections are distinct:** when the agent judges the experiments need a GPU / are too heavy, or when a worker exceeds the **per-experiment wall-clock cap** (default 1 hour, configurable) or memory ceiling, the Project transitions to `rejected` with a `rejection_reason` (not `failed`, not an error). The agent-pipeline budget and the per-experiment cap are **two independent, separately configurable caps** (defaults: 1 hour wall-clock, a configurable memory ceiling, both configurable).
- **Transactional integrity (Req 6.5, Property 6).** Every multi-row persist runs in a single transaction; a failure rolls back so no partial record remains and prior records are unchanged.
- **Agent-owned external work.** All GitHub/git operations happen inside the agent container via `gh`/`git` and surface to the backend only as reported results or a stage error; the backend holds no `RepoService` and no `LLMService`. The agent leaves any private source repo untouched by copying files into a new private repo rather than mutating the original.
- **Container/agent failures.** Agent or worker container failures surface as pipeline-stage errors (→ `failed` with message); resource-cap breaches surface as `rejected`. `ContainerService.teardown` runs in a `finally` so containers are always cleaned up. The `/api/internal/experiments` route is gated by a **per-project** agent token: a token/project mismatch or an attempt to enqueue an experiment not declared for that project → `403`; an unknown project → `404`.
- **Health check (Req 7.4, 7.5).** `GET /api/health` runs a lightweight `SELECT 1`: reachable → `200`, unreachable → `503` with a descriptive message, within 2s.

## Testing Strategy

Stack per steering: **pytest** + **httpx2** (ASGI transport) against the FastAPI app, **pytest-cov** gated at 100%, **ruff** format/lint, **pyrefly** type check. Postgres is required for tests (no SQLite); CI runs a Postgres service container and points `DATABASE_URL` at it. The remaining external seams (`AgentRunner`, `ContainerService`, `WorkerPool`, `EmbeddingService`, `EdgeBuilder`) are substituted with fakes through their Protocols (Req 8.3, 8.4), so the pipeline and verification logic are tested deterministically without Docker, GitHub, or a model provider. A fake `AgentRunner` returns a canned `AnalysisResult`, repo URL, experiments, and fix records — and can simulate a `rejection_reason`.

### Property-based tests (Hypothesis)

PBT applies: the core domain logic (state machine, access rules, KB-add feed ranking, per-metric relative-tolerance comparison, persistence round-trips, serialized execution) consists of pure/decidable rules over a large input space. We use **Hypothesis** (the standard Python PBT library) — not hand-rolled generators — with **≥100 iterations** per property. Each test is tagged with a comment referencing its design property, in the form:

`# Feature: backend-systems-design, Property {n}: {property text}`

Each of the eight Correctness Properties maps to exactly **one** Hypothesis property test:

- **P1** — generate random transition sequences; assert only legal edges apply and `completed`/`failed`/`rejected` are absorbing (`advance_status`).
- **P2** — generate random Users, Teams, Memberships, Projects; assert read/modify permission equals the access predicate.
- **P3** — generate random team-creation + membership-change sequences; assert the leader count stays exactly one.
- **P4** — generate random Project sets plus per-team KB-add events; assert the feed equals the public subset in `(kb_add_count desc, created_at desc)` order.
- **P5** — generate random `(metrics_fixed, metrics_baseline, rtol)` maps; assert `reproduced` equals "all metrics within `abs(fixed - baseline) <= rtol * abs(baseline)`".
- **P6** — generate random entities; assert persist-then-fetch-by-UUID equality, and that an injected failure leaves no partial row.
- **P7** — generate random Project/AgentSession creations; assert attribution fields always reference existing Users.
- **P8** — generate random enqueue sequences and assert the queue consumer never reports two runs `running` at once (model-based check over the serialized queue).

### Example-based unit tests

- Error/edge paths that are specific rather than universal: missing `DATABASE_URL` / non-Postgres URL startup failures (Req 6.2, 6.3); `422` on malformed JSON and bad repo URL (Req 1.4, 1.5, 7.2); `400` malformed id, `404` unknown id/route (Req 5.5, 5.6, 7.6); `403` non-member and non-leader paths (Req 11.3, 14.6, 10.4); missing `KIRO_API_KEY` → `failed` before the agent runs, missing `GITHUB_TOKEN` → `failed` at repo acquisition (Req 2.6, 3.6); malformed agent `AnalysisResult` persists no Analysis_Result (Req 2.5); the `rejected` paths (agent reports a GPU/too-heavy judgement; a worker run exceeds the wall-clock or memory cap) persist a `rejection_reason` and reach `rejected`, not `failed`; per-project agent-token scope violation and undeclared-experiment enqueue → `403`; empty-feed and zero-fix-records cases (Req 15.5, 4.5).
- No-repo-linked path: a submission without a linked repository drives the agent's search/scaffold acquisition and continues through the tracks.
- Adding a public Project's Paper to a team KB via `public_project_id` creates a `KB_Node` and bumps that project's `kb_add_count`.

### Integration / smoke tests

- `GET /api/health` → `200` when DB reachable, `503` when not (Req 7.4, 7.5).
- OpenAPI schema is served and covers every `/api/*` route (Req 7.3).
- One end-to-end pipeline run with fakes for all external seams: submit → status advances through the machine → Report persisted and retrievable (including a run that ends in `rejected`).
- `ContainerService` and `KiroCliAgentRunner` get thin integration tests behind their interfaces; the real Docker/Kiro path (including the agent's `gh`/`git` work) is exercised manually for the demo (not run 100×), since it tests external tooling rather than our logic.
