# Implementation Plan: Backend Systems Design

## Overview

This plan builds the Paperstein backend incrementally in Python 3.14 (uv project under
`backend/`, FastAPI + Uvicorn, SQLModel, Postgres-only via `DATABASE_URL`). It starts with
the project scaffold and tooling gate, then the data layer (engine/session, models,
dependencies), then the pure status machine, then the HTTP route surface, then the pipeline
(orchestrator, serialized experiment queue, agent/container/worker seams, verification loop),
then report generation. The Knowledge Base and the real Docker/Kiro integrations are ordered
late and marked optional, per the hackathon priority on the pipeline.

**Status.** The plan below is the original one. The implementation later moved the pipeline into the agent
(see Tasks 22 to 30 at the end). Tasks whose behavior was replaced stay checked, with a note saying what
replaced them. Task 20.1 is done and Task 20.2 is superseded by `.kiro/specs/skypilot-slurm`.

Every external seam (`AgentRunner`/`KiroCliAgentRunner`, `ContainerService`, `WorkerPool`,
`EmbeddingService`, `EdgeBuilder`) lives behind a `Protocol` with a fake used in tests, so the
pipeline and verification logic are tested deterministically without Docker, GitHub, or a model
provider. Each step builds on the previous and ends wired into the app. All fixed value sets are
`Literal` type aliases (never enums), persisted as `str`. Tests use pytest + httpx2 (ASGI
transport) against an ephemeral Postgres, with `pytest-cov` gated at `--cov-fail-under=100`.

## Tasks

- [x] 1. Scaffold the uv backend project and tooling gate
  - Run `uv init` under `backend/` to create the project; add `app/` package (`app/__init__.py`)
    and `tests/` directory
  - Write `backend/pyproject.toml`: `requires-python = ">=3.14"`; runtime deps `fastapi`,
    `uvicorn`, `sqlmodel`, `pgvector`, `httpx2`; dev deps `pytest`, `pytest-cov`, `hypothesis`,
    `pyrefly` (add via `uv add` / `uv add --dev` so `uv.lock` stays in sync and is committed)
  - Configure `[tool.ruff]` (line length 100, format + lint), `[tool.pyrefly]`, and
    `[tool.pytest.ini_options]` with
    `addopts = "--cov=app --cov-report=term-missing --cov-fail-under=100"`
  - Add `backend/.python-version` pinning Python 3.14; ensure `.gitignore` covers `.venv`,
    `__pycache__`
  - Add a trivial `app/main.py` placeholder app so `uv run pytest`, `uv run ruff check .`, and
    `uv run pyrefly check` all run clean on an empty surface
  - _Requirements: 6.1, 7.1_

- [x] 2. Set up CI (GitHub Actions)
  - Create `.github/workflows/ci.yml` running on every pull request and on pushes to `main`
  - Define two separate, parallel jobs so backend and frontend failures are isolated:
    - **Backend job**: set up uv, install Python 3.14 (`uv python install 3.14`), `uv sync`, then
      run `uv run ruff format --check .`, `uv run ruff check .`, `uv run pyrefly check`, and
      `uv run pytest` (pytest-cov gates at `--cov-fail-under=100`); run a **Postgres service
      container** in the job and point `DATABASE_URL` at it (there is no SQLite fallback — tests
      need real Postgres); cache the uv cache
    - **Frontend job**: set up Bun, `bun install`, then `bun run lint`, `bun run build` (includes
      typecheck), and `bun test --coverage` (fails under 100%); cache Bun's cache / lockfile-keyed
  - Keep the workflow minimal and correct; no deploy steps (no deploy target yet)
  - Required status checks / branch protection requiring these checks are configured in the GitHub
    repo settings (out of band from the workflow file) so merges are blocked on red
  - _Steering: workflow (CI/CD standards — lint + typecheck + tests at 100% coverage on every PR)_

- [x] 3. Database engine, session, and startup validation
  - [x] 3.1 Implement `app/db.py` async engine/session from `DATABASE_URL`
    - Read `DATABASE_URL` from the environment; raise with message `"DATABASE_URL required"`
      when unset or empty; raise a "Postgres connection string is required" message when it does
      not begin with `postgresql://`
    - Create the async engine and an async session factory; expose a `get_session` dependency
      (async generator) and a pgvector setup/registration hook for engine init
    - _Requirements: 6.1, 6.2, 6.3_
  - [x]* 3.2 Write unit tests for `DATABASE_URL` validation
    - Assert unset/empty raises `"DATABASE_URL required"`; non-`postgresql://` raises the Postgres
      message; a valid `postgresql://` URL constructs the engine
    - _Requirements: 6.2, 6.3_

- [x] 4. Data model: Literal aliases and all SQLModel entities
  - [x] 4.1 Define `Literal` type aliases and shared column helpers in `app/models.py`
    - `type Role`, `type Visibility`, `type ProjectStatus`, `type FixCategory`, `type RunVariant`,
      `type RunStatus` as `Literal[...]`; shared UUID4 PK default and UTC `created_at` default
      (≥1s precision) helpers; no `Enum` subclasses
    - _Requirements: 6.6, 6.7_
  - [x] 4.2 Implement identity and ownership entities
    - `User` (`id`/`uid`, `name`, `auth_reference`, `created_at`), `Team`, `Membership`
      (`user_id`, `team_id`, `role: Role` stored as `str`, unique `(user_id, team_id)`)
    - _Requirements: 6.4, 9.1, 10.1, 10.2_
  - [x] 4.3 Implement project and paper entities
    - `Project` (`team_id`, `paper_id`, `created_by_user_id`, `visibility` default `private`,
      `status` stored as `str`, `repo_url`, `error_message`, `rejection_reason`, `metadata` JSONB,
      `created_at`), `Paper` (`source_ref`, `extracted_metadata` JSONB,
      `repository_reference_id`), `Repository_Reference` (`host_url`, `owner`, `name`)
    - _Requirements: 6.4, 6.6, 6.7, 11.1, 11.2_
  - [x] 4.4 Implement analysis, fix, session, experiment, run, and report entities
    - `Analysis_Result` (`project_id`, `content` JSONB), `Fix_Record` (`project_id`,
      `category: FixCategory` as `str`, `summary` ≤500 non-empty, `created_at`), `AgentSession`
      (`session_id`, `project_id`, `team_id`, `started_by_user_id`, `started_at` UTC,
      `agent_metadata` JSONB), `Experiment` (`project_id`, name/number, `hyperparameters` JSONB,
      `config_found: bool`), `ExperimentRun` (`experiment_id`, `variant` as `str`,
      `metrics: dict[str, float]` JSONB, `status` as `str`, `artifact_ref`, `created_at`,
      `finished_at`), `Report` (`project_id` unique, `reproduced`, `not_reproduced`, `repo_url`,
      `rejected_for_resources`, `rejection_reason`, `summary`, `created_at`)
    - _Requirements: 6.4, 12.1, 13.2, 16.2, 18.1_
  - [x] 4.5 Implement Knowledge Base entities with pgvector
    - `Knowledge_Base` (`team_id` unique), `KB_Node` (`knowledge_base_id`, `paper_id`,
      `embedding: Vector` pgvector column), `KB_Edge` (`knowledge_base_id`, `src_node_id`,
      `dst_node_id`, `relationship` as `str`, `weight`)
    - _Requirements: 6.4, 14.1, 14.2, 14.4_
  - [x]* 4.6 Write property test for persist-and-retrieve round trip
    - **Property 6: Persist-and-retrieve round trip; no partial record on failure**
    - **Validates: Requirements 6.4, 6.5, 1.6**
  - [x]* 4.7 Write property test for attribution always set
    - **Property 7: Attribution is always set**
    - **Validates: Requirements 9.3, 11.1, 13.1**

- [x] 5. Dependency injection: user resolution and team guards
  - [x] 5.1 Implement `app/deps.py` current-user resolver and team guards
    - `get_current_user` resolving the opaque `X-Auth-Reference` header to a seeded `User` (demo
      stub; superseded by Task 22, which resolves a JWT bearer token); `require_team_member` (403 when no Membership in `team_id`); `require_team_leader`
      (403 unless the Membership `role` is `leader`); reuse the `get_session` dependency
    - _Requirements: 9.2, 10.4, 11.3, 11.5, 14.6_
  - [x]* 5.2 Write property test for private access invariant
    - **Property 2: Private access invariant**
    - **Validates: Requirements 11.3, 11.4, 11.5**
  - [x]* 5.3 Write property test for exactly one leader per team
    - **Property 3: Exactly one leader per team**
    - **Validates: Requirements 10.1, 10.3**

- [x] 6. Project status machine
  - [x] 6.1 Implement `advance_status` transition helper (the legal set is now
    `submitted → running → completed | failed | rejected`; see Task 25)
    - Define the legal `ProjectStatus` transition set and an `advance_status(project, target)`
      helper that asserts the target is a legal successor and that `completed`/`failed`/`rejected`
      are absorbing; persist the transition via the session
    - _Requirements: 2.1, 3.1, 4.1, 4.4_
  - [x]* 6.2 Write property test for legal-transition-only status advances
    - **Property 1: Project status only advances through legal transitions**
    - **Validates: Requirements 2.1, 3.1, 4.1, 4.4, 4.7**

- [x] 7. Health route and app wiring
  - [x] 7.1 Implement `app/routes/health.py` and lifespan wiring
    - `GET /api/health` runs `SELECT 1`: reachable → `200` within 2s, unreachable → `503` with a
      descriptive message; register the router under `/api` and wire the lifespan
      `DATABASE_URL` validation into `app/main.py`
    - _Requirements: 7.1, 7.4, 7.5_
  - [x]* 7.2 Write integration tests for health + OpenAPI surface
    - `200` when DB reachable, `503` when not; OpenAPI schema served and covers `/api/*`;
      unknown `/api/` path → `404`
    - _Requirements: 7.3, 7.4, 7.5, 7.6_

- [x] 8. Project submission and retrieval routes
  - [x] 8.1 Implement `POST /api/teams/{team_id}/projects` submission
    - Member-guarded; validate the paper `source_ref` (1–2048 chars) and optional repository URL
      against `https://github.com/{owner}/{name}` using Pydantic semantic types; create Paper,
      optional `Repository_Reference`, and `Project` (`status=submitted`, owning team,
      `created_by_user_id`, visibility default `private`) in one transaction; return `201` with id
      and status; `422` when both source ref and repo are omitted or the URL is malformed (no
      Project created); `500` with no partial data on persist failure; launch the pipeline task
    - _Requirements: 1.1, 1.2, 1.3, 1.4, 1.5, 1.6, 11.1, 11.2_
  - [x] 8.2 Implement `GET /api/projects/{project_id}` and `GET /api/teams/{team_id}/projects`
    - Single project: return id, status, repo reference, acquired repo URL when present,
      fix-records list when `completed` (empty list when none), `error_message` when `failed`,
      `rejection_reason` when `rejected`, and the report; enforce access (member or public
      project, else `403`); `400` on malformed id, `404` on unknown id; list route returns the
      acting user's team projects (empty collection when none)
    - _Requirements: 5.1, 5.2, 5.3, 5.4, 5.5, 5.6, 5.7, 5.8, 11.3, 11.4, 16.4_
  - [x]* 8.3 Write tests for submission and retrieval happy and error paths
    - `201` success; `422` missing-both and bad-URL (no Project); `500` persist failure; status /
      repo-url / fix-records / error / rejection-reason shapes; `400`/`404`/`403`; empty list
    - _Requirements: 1.3, 1.4, 1.5, 5.3, 5.4, 5.5, 5.6, 5.7, 5.8, 11.3_

- [x] 9. Agent session and feed routes
  - [x] 9.1 Implement `GET /api/sessions/{session_id}`
    - Return the `AgentSession` only when the acting user is a member of the session's owning
      team, else `403`
    - _Requirements: 18.3_
  - [x] 9.2 Implement `GET /api/feed` home feed
    - Return every `public` Project across teams, ranked by `kb_add_count` (distinct teams whose
      KB holds the project's Paper) descending, `created_at` descending as tiebreaker; exclude
      private; empty feed when no public project
    - _Requirements: 20.1, 20.2, 20.3, 20.4, 20.5_
  - [x]* 9.3 Write property test for the home feed ranking
    - **Property 4: Home feed is exactly the public projects in rank order**
    - **Validates: Requirements 15.1, 15.2, 15.3, 15.4**
  - [x]* 9.4 Write unit tests for session access and empty feed
    - `403` non-member session read; empty feed with no public projects
    - _Requirements: 18.3, 20.5_

- [x] 10. Internal per-project experiment-submission route (still present; the agent now uses MCP, Task 26)
  - [x] 10.1 Implement `POST /api/internal/experiments`
    - Gate by the per-project agent token minted at container launch; enqueue only
      `ExperimentRun`s for Experiments already declared for that specific project; `403` on
      token/project mismatch or undeclared experiment; `404` on unknown project
    - _Requirements: 17.1, 17.2, 17.3, 17.4_
  - [x]* 10.2 Write unit tests for token scope enforcement
    - Matching token enqueues a declared experiment; mismatched token → `403`; undeclared
      experiment → `403`
    - _Requirements: 17.3, 17.4_

- [x] 11. Checkpoint - routes and data layer
  - Ensure all tests pass, ask the user if questions arise.

- [x] 12. Verification comparison
  - [x] 12.1 Implement `app/pipeline/verify.py` `reproduced`
    - `DEFAULT_RTOL = 0.02`; `reproduced(metrics_fixed, metrics_baseline, rtol)` returns true iff
      every compared metric satisfies `abs(fixed - baseline) <= rtol * abs(baseline)`
    - _Requirements: 14.2_
  - [x]* 12.2 Write property test for the reproduced flag
    - **Property 5: Reproduced flag matches the per-metric relative-tolerance comparison**
    - **Validates: Requirements 4.4**

- [x] 13. External seams: Protocols and fakes
  - [x] 13.1 Define `AgentRunner`, `ContainerService`, `WorkerPool` Protocols and shared types
    - `app/pipeline/agent.py` `AgentRunner` Protocol + `AgentResult`/`AgentContext`;
      `app/pipeline/containers.py` `ContainerService` + `WorkerPool` Protocols +
      `ExperimentOutcome`; ensure the backend only ever accesses these through the Protocols
    - _Requirements: 8.1, 8.2, 8.8, 8.9_
  - [x] 13.2 Implement in-test fakes for every seam
    - Fake `AgentRunner` returning a canned `AnalysisResult`, repo URL, experiments, fix records,
      and able to simulate a `rejection_reason`; fake `ContainerService`/`WorkerPool` returning
      canned outcomes (including cap-exceeded); wire DI overrides so tests substitute them
    - _Requirements: 8.4, 8.5, 8.6_

- [x] 14. Serial-by-default experiment queue and worker execution (still current)
  - [x] 14.1 Implement `app/pipeline/queue.py` `ExperimentQueue`
    - In-process `asyncio.Queue` with a single consumer task by default so exactly one
      `ExperimentRun` is `running` at any instant (serial by default; up to
      `PAPERSTEIN_PARALLEL_RUNS` concurrent runs, only with the SkyPilot worker); `enqueue(run_id)`
      drives each run through the `WorkerPool`
    - _Requirements: 13.1, 13.3_
  - [x] 14.2 Implement worker run bounds and metric capture through the queue
    - Each run captures `metrics: dict[str, float]`, status, and an artifact/stdout reference;
      bound each run by the configurable per-experiment wall-clock cap (default 3600s) and memory
      ceiling; exceeding either moves the Project to `rejected` with a `rejection_reason`
    - _Requirements: 13.2, 13.4, 15.2_
  - [x]* 14.3 Write property test for serial-by-default execution
    - **Property 8: Experiments execute serially by default**
    - **Validates: Requirements 4.1, 4.2**

- [x] 15. Pipeline orchestrator (superseded by Task 25: the orchestrator is now a thin launcher and the
  steps below happen inside the agent; sub-tasks stay checked as history)
  - [x] 15.1 Implement `app/pipeline/orchestrator.py` driving the DAG
    - Background `asyncio` task: `submitted → analyzing` (fail before invoking the agent when
      `KIRO_API_KEY` is absent/empty), invoke `AgentRunner`, persist `Analysis_Result` and one
      `Experiment` per declared experiment with `config_found`; `analyzing → forking`; persist the
      acquired repo URL and `Repository_Reference` (fail when `GITHUB_TOKEN` absent/empty);
      `forking → fixing` fan-out to Track A (enqueue baseline runs for `config_found`) and Track B
      (persist reported `Fix_Record`s); all transitions through `advance_status`; persist a
      `started_by_user_id` AgentSession
    - _Requirements: 2.1, 2.2, 2.3, 2.6, 3.1, 3.2, 3.3, 3.5, 4.1, 4.2, 4.3, 4.5, 12.1, 12.2, 12.3, 13.1, 18.1, 18.4_
  - [x] 15.2 Implement timeouts, failure, and rejection handling
    - Enforce the single end-to-end agent-pipeline wall-clock budget (default 3600s) → `failed`
      with a timeout `error_message`; malformed `AnalysisResult` → `failed`, persist no
      `Analysis_Result`; fix-operation failure → `failed` retaining persisted `Fix_Record`s;
      agent-reported GPU/too-heavy judgement → `rejected` with `rejection_reason`; keep the
      agent-pipeline budget independent of the per-experiment cap
    - _Requirements: 2.4, 2.5, 3.4, 4.6, 15.1, 15.3, 15.4_
  - [x] 15.3 Implement the verification loop (gate + bounded retries) (superseded: no backend loop
    exists; the agent verifies and `verify.reproduced` remains as a helper)
    - `fixing → verifying`; re-run the smaller experiments on fixed code producing `fixed`-variant
      `ExperimentRun`s; compare each via `verify.reproduced`; on mismatch let the agent fix and
      re-run, bounded by a configured max retry count; `verifying → completed` when all within
      tolerance or retries exhausted without an unrecoverable error
    - _Requirements: 13.1, 14.1, 14.2, 14.3, 14.4_
  - [x]* 15.4 Write unit tests for orchestrator failure and rejection paths
    - Missing `KIRO_API_KEY` → `failed` before agent runs; missing `GITHUB_TOKEN` → `failed` at
      acquisition; agent-budget timeout → `failed`; malformed analysis persists no
      `Analysis_Result`; fix failure retains `Fix_Record`s; GPU/too-heavy → `rejected`; worker
      cap exceeded → `rejected` (not `failed`); no-repo-linked search/scaffold path
    - _Requirements: 2.4, 2.5, 2.6, 3.4, 3.5, 4.6, 15.1, 15.2, 15.4_

- [x] 16. Report generation (now written by `write_report` and by a resource-breach rejection; a
  `failed` Project has no Report)
  - [x] 16.1 Implement report persistence at terminal state
    - When a Project reaches a terminal state, persist exactly one `Report`: which experiments
      reproduced vs not (from per-metric comparisons), the cleaned repo URL, and — when
      `rejected` — `rejected_for_resources` with the `rejection_reason`; surfaced via
      `GET /api/projects/{project_id}`
    - _Requirements: 16.1, 16.2, 16.3, 16.4_
  - [x]* 16.2 Write unit tests for report contents across terminal states
    - `completed` report lists reproduced/not-reproduced and repo URL; `rejected` report records
      rejected-for-resources + reason
    - _Requirements: 16.2, 16.3_

- [x] 17. Checkpoint - pipeline end to end
  - Ensure all tests pass, ask the user if questions arise.

- [x] 18. End-to-end pipeline integration tests (fakes)
  - [x]* 18.1 Write end-to-end smoke tests with fakes for all seams
    - Submit → status advances through the machine → `Report` persisted and retrievable, for a
      completed run and for a run that ends in `rejected`
    - _Requirements: 1.1, 5.1, 16.1, 16.4_

- [x] 19. Knowledge Base (LOW PRIORITY — late)
  - [x] 19.1 Implement `app/embeddings.py` `EmbeddingService` + `EdgeBuilder` seams
    - `EmbeddingService.embed` (provider/model from env, optional `LLM_API_KEY`); `EdgeBuilder`
      computing candidate edges by authors, keywords, and/or semantic embedding similarity; add a
      thin default implementation and an in-test fake
    - _Requirements: 8.3, 8.7, 14.5_
  - [x] 19.2 Implement `app/routes/knowledge.py` KB add and search
    - `POST /api/teams/{team_id}/knowledge/papers` (member) accepts a raw paper source or a
      `public_project_id` reference (adds that public Project's Paper, bumping its
      `kb_add_count`), creates a `KB_Node`, and computes/persists `KB_Edge`s against existing
      nodes; `POST /api/teams/{team_id}/knowledge/search` returns nodes ranked by semantic
      relevance (member only, else `403`); auto-add a Project's Paper to its team KB on creation
    - _Requirements: 14.1, 14.2, 14.3, 14.4, 14.5, 14.6, 14.7_
  - [x]* 19.3 Write unit tests for KB add, edges, and search access
    - Adding via `public_project_id` creates a node and bumps `kb_add_count`; edges computed on
      add; `403` non-member search
    - _Requirements: 14.4, 14.5, 14.7_

- [x] 20. Real integrations (LOW PRIORITY — late, optional)
  - [x]* 20.1 Implement `KiroCliAgentRunner` behind `AgentRunner`
    - Done (PRs #75 to #77, #80). It launches `kiro-cli chat --no-interactive --agent paperstein`
      with the rendered prompt, `cwd` set to the per-project workspace, and `KIRO_API_KEY` and
      `GITHUB_TOKEN` in the subprocess environment only. The per-project config is the copied agent
      definition with the MCP URL set to the backend. It does not parse structured output: the agent
      reports through MCP tools (Task 26) and the transcript is streamed to a file. The end-to-end
      budget fails the Project on timeout.
    - _Requirements: 2.4, 8.1, 23_
  - [x]* 20.2 ~~Implement Docker `ContainerService` + `LocalDockerWorkerPool`~~ **Superseded by the
    SkyPilot spec** (`.kiro/specs/skypilot-slurm`). The agent runs as a host subprocess and workers are
    `SubprocessWorkerPool` (local) or `SkyPilotWorkerPool` (Slurm). No Docker `ContainerService` was
    built; the Protocol remains unused (Requirement 8.5).
    - _Requirements: 8.2, 13.4, 15.2, 13.6, 13.7_

- [x] 21. Final checkpoint - full suite green at 100% coverage
  - Ensure all tests pass, ask the user if questions arise.

## Work added after the original plan

These tasks describe what was built after the plan above, in merge order. PR numbers are from `git log`.

- [x] 22. Real authentication (#64, #65, #67)
  - bcrypt password hashing and HS256 JWTs (`app/security.py`), `Authorization: Bearer` resolution in
    `get_current_user`, `POST /api/users` and `POST /api/sessions`; `JWT_SECRET` is required at startup
  - _Requirements: 9, 21_
- [x] 23. Account, team, and project management routes (#62, #68, #69, #70)
  - `/api/me*`, team detail, rename, delete, and member add/remove, project update and delete
    (leader only), cascade deletes
  - _Requirements: 5.8, 10, 11.5, 21.7_
- [x] 24. Local CPU worker and run-spec contract (#73, #74, #75)
  - `SubprocessWorkerPool`, `RunSpec` on `ExperimentRun`, `ResourceEnvelope`, per-run log files, and an
    end-to-end CPU pipeline test
  - _Requirements: 13.1, 13.2, 13.4, 13.7_
- [x] 25. Agent-driven orchestrator and the collapsed status model (#77)
  - `ProjectStatus` becomes `submitted → running → completed | failed | rejected`; the orchestrator
    only launches the agent, enforces credentials and the budget, and fails a Project the agent left
    non-terminal
  - _Requirements: 2, 3, 4, 14, 15, 16_
- [x] 26. In-process MCP server (#76)
  - Seven token-gated tools at `/mcp` sharing `app/agent_auth.py` with the internal route
  - _Requirements: 12, 13.1, 13.5, 17, 22_
- [x] 27. Per-project workspaces and the real agent path (#80, #90)
  - `workspace.py`, agent definition provisioning, MCP endpoint override, transcript streaming
  - _Requirements: 22.6, 23_
- [x] 28. SkyPilot worker pool for Slurm (#78, #81 to #89)
  - `SkyPilotWorkerPool`, infra and accelerator config, enforced time limit, uv bootstrap, metrics
    through the job log, per-run cluster teardown, opt-in live test, usage-telemetry fix, and a verified
    fastText run on Scholar (see `.kiro/specs/skypilot-slurm`)
  - _Requirements: 8.2, 13.6, 15.2_
- [x] 29. Forks, startup checks, and recovery (#79, #88, #91, #92, #93)
  - Fork into an organization, one fork per repository, a branch per project, a reported repo URL,
    stale-schema detection, and recovery of interrupted projects and runs
  - _Requirements: 3, 6.8, 24_
- [x] 30. Project results API (#95) and its UI (#96)
  - `Experiment.paper_metrics` and `declare_experiment(paper_metrics=...)`; project detail fields
    `paper_source_ref`, `analysis`, and `experiments[]` with runs and a `reproduced` flag;
    `GET /api/projects/{id}/transcript`
  - _Requirements: 12.3, 25_

## Notes

- Tasks marked with `*` are optional (tests and the late/real-integration work) and can be skipped
  for a faster MVP; the pipeline with fakes is the hackathon priority.
- The Knowledge Base (task 19) and the real integrations (task 20) were ordered late and marked
  optional. The Kiro CLI path is exercised manually for the demo, not in CI, because CI has no Kiro
  CLI or credits.
- Each task references specific requirement sub-clauses for traceability, and each builds on prior
  tasks, ending wired into the app — no orphaned code.
- All eight correctness properties have a dedicated Hypothesis property test (tasks 4.6, 4.7, 5.2,
  5.3, 6.2, 9.3, 12.2, 14.3), tagged
  `# Feature: backend-systems-design, Property n: ...` and run at ≥100 iterations.
- Coverage is enforced at 100% via `pytest-cov`; reaching the gate means exercising failure
  branches, not only success paths.

## Task Dependency Graph

```json
{
  "waves": [
    { "id": 0, "tasks": ["3.1", "4.1"] },
    { "id": 1, "tasks": ["2", "3.2", "4.2", "4.3", "12.1"] },
    { "id": 2, "tasks": ["4.4", "4.5", "12.2"] },
    { "id": 3, "tasks": ["4.6", "4.7", "5.1", "6.1", "13.1"] },
    { "id": 4, "tasks": ["5.2", "5.3", "6.2", "7.1", "13.2"] },
    { "id": 5, "tasks": ["7.2", "8.1", "9.1", "9.2", "10.1", "14.1", "19.1"] },
    { "id": 6, "tasks": ["8.2", "9.3", "9.4", "10.2", "14.2", "19.2"] },
    { "id": 7, "tasks": ["8.3", "14.3", "15.1", "19.3", "20.1", "20.2"] },
    { "id": 8, "tasks": ["15.2", "15.3"] },
    { "id": 9, "tasks": ["15.4", "16.1"] },
    { "id": 10, "tasks": ["16.2", "18.1"] }
  ]
}
```
