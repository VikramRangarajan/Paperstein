# Requirements Document

## Introduction

This document specifies the backend of Paperstein, a hackathon-scale service that takes an academic paper (and/or its code repository), hands it to an autonomous coding agent, and gets back a cleaned-up repository plus a persisted Report. The agent reads the paper, finds or creates a repository, fixes the code, runs the paper's experiments, and decides for each one whether it reproduced. A paper that needs more compute than the deployment grants is rejected for resources instead of failing.

**Status of this document.** The first version of this spec described a staged pipeline driven by the Backend (`analyzing → forking → fixing → verifying`) with the agent in a Docker container. The implementation took a simpler shape, and this version describes that shape. Requirements whose numbers survive keep their number; requirements that no longer hold are kept and marked "Superseded by ..." instead of being deleted.

**How it works now.**

- The Project has a small lifecycle: `submitted → running → completed | failed | rejected`.
- One long-running coding agent, the headless Kiro CLI (`kiro-cli chat --no-interactive`), does the whole job. The Backend runs it as a **local subprocess** on the host, with a per-project **workspace directory** as its working directory. There is no agent container.
- The agent reports back only through **MCP tools** served in-process by the Backend at `/mcp` (`write_analysis`, `set_activity`, `declare_experiment`, `submit_experiment`, `get_experiment_result`, `record_fix`, `write_report`). Each call carries a per-project agent token.
- Experiments run through the **WorkerPool** interface. Two implementations exist: `SubprocessWorkerPool` (local CPU subprocess, the default) and `SkyPilotWorkerPool` (a SkyPilot job on a Slurm cluster, selected with `WORKER_BACKEND=skypilot`; see `.kiro/specs/skypilot-slurm`). A single in-process queue runs one experiment at a time.
- Whether an experiment reproduced is the **agent's verdict**, delivered with `write_report`.
- Forks go to **one fork per upstream repository** in a configurable GitHub organization, with **one branch per project** (`paperstein/<project_id>`).
- On startup the Backend fails the queued or running experiment runs and the launched, running Projects that a previous process left behind.
- Authentication is real: password sign-up, login, and JWT bearer tokens.

The ownership and access boundary is the Team; the actor is the User. Every artifact (projects, analysis results, fix records, experiments, runs, reports, agent sessions, the knowledge base) is owned by a Team. A User belongs to many Teams. Access depends on whether the acting User is a member of the owning Team (and, for leader-only actions, the Team's leader). Attribution is a User reference stamped on the created record.

A `rejected` terminal state is a capability gap: the reproduction is possible in principle but needs more than the deployment grants (a GPU, too much memory, or too much wall-clock time). It is distinct from `failed` (an error) and carries a `rejection_reason`.

There is no project forking or reuse inside Paperstein: a Project has no source project reference and no fork count. What a User does with a public Project is add its Paper to their own team's Knowledge_Base and view its repository URL. Public Projects appear in a global home feed ranked by how many distinct teams added the Project's Paper to their Knowledge_Base.

**Scope.** The persistent data model, the HTTP API under `/api/*`, the MCP tool surface at `/mcp`, and the backend architecture that launches the agent, queues experiments, and records the outcome. The backend is Python 3.14, FastAPI, Uvicorn, and SQLModel on Postgres (`DATABASE_URL`). The agent, the worker pool, and the knowledge-base embedding are each behind a typed interface that tests replace with fakes.

**Non-goals.** Frontend implementation; deployment pipelines; durable pipeline state (the agent subprocess and the experiment queue live in the backend process, and a restart fails whatever was in flight, see Requirement 24); one backend per database (a second backend sharing a database would fail the first one's in-flight work on startup); a personal per-user knowledge base; the prompt wording and fix heuristics the agent uses beyond their inputs and outputs.

## Glossary

- **Backend**: The FastAPI application that serves `/api/*` and `/mcp`, persists data to Postgres, launches the agent, and runs the experiment queue.
- **User**: A persisted actor with a unique `id`, a display `name`, a unique `username`, and a bcrypt `password_hash`. A User belongs to many Teams. The User is the unit of attribution, never of ownership.
- **Access_Token**: A signed JWT (HS256) whose `sub` is a User id and which expires 12 hours after issue. Signed with `JWT_SECRET`.
- **Team**: The ownership and access boundary. A Team owns Projects and exactly one Knowledge_Base, and has one or more members.
- **Membership**: A persisted association between a User and a Team carrying a Role.
- **Role**: `leader` or `member`. Each Team has exactly one `leader` Membership.
- **Owning_Team**: The Team that owns a given artifact.
- **Agent** (also **AgentRunner**): The coding agent. The production AgentRunner is `KiroCliAgentRunner`, which spawns the headless Kiro CLI as a subprocess with the custom agent `paperstein` (`.kiro/agents/paperstein.json`). `AgentRunner` is the typed interface; tests substitute a fake.
- **Workspace**: The per-project directory `<PAPERSTEIN_WORKSPACE_DIR>/<project_id>` (default `workspaces/`). It is the Agent's working directory and the working directory of every experiment run for that Project. The Backend copies the agent definition into `<workspace>/.kiro/agents/` with the `paperstein` MCP server URL set to the Backend's configured MCP endpoint.
- **Agent_Token**: A per-project secret minted when the pipeline launches, stored in `project_metadata['agent_token']`, and presented on every MCP tool call (and on the internal route).
- **MCP_Tools**: The agent-facing tools served at `/mcp`: `write_analysis`, `set_activity`, `declare_experiment`, `submit_experiment`, `get_experiment_result`, `record_fix`, `write_report`.
- **Project**: A team-owned unit of work created once per Paper, with a name, a Paper, metadata, a Visibility, a `created_by_user_id`, an optional `repo_url`, an optional `activity` line, an optional `transcript_path`, and a Project_Status.
- **Project_Status**: One of `submitted`, `running`, `completed`, `failed`, `rejected`. `submitted` moves only to `running`; `running` moves to `completed`, `failed`, or `rejected`; the last three are absorbing.
- **Visibility**: `public` or `private`.
- **rejection_reason**: A human-readable description of the capability gap that rejected a Project.
- **Paper**: A persisted record with a source reference (URL or uploaded reference), extracted metadata, and an optional Repository_Reference.
- **Repository_Reference**: A persisted record of a source repository by host URL, owner, and name.
- **Analysis_Result**: A persisted JSON document the Agent writes with `write_analysis`.
- **Fix_Record**: A persisted record of one cleanup change the Agent reports with `record_fix`, with a category and a summary.
- **Experiment**: A persisted paper-declared experiment for a Project: name, number, hyperparameters, `config_found`, and `paper_metrics` (the numbers the paper reports). Created by `declare_experiment`.
- **ExperimentRun**: One execution of an Experiment: a variant (`baseline` for the acquired code, `fixed` for the cleaned code), a `metrics` map, a status (`queued`, `running`, `succeeded`, `failed`), a log file reference in `artifact_ref`, and an optional `run_spec`.
- **RunSpec**: The workload the Agent supplies for a run: `setup` shell lines, `run` shell lines, and a `metrics_path`. The Agent never supplies resources.
- **Resource_Envelope**: The server-owned compute grant per run: CPU count, memory (MB), and wall-clock seconds, read from `PAPERSTEIN_RUN_CPUS`, `PAPERSTEIN_RUN_MEMORY_MB`, and `PAPERSTEIN_RUN_WALLCLOCK_SECONDS`. The same numbers are written into the Agent's prompt.
- **Report**: The persisted per-Project summary: the Experiment ids that reproduced and did not, the repository URL, whether the Project was rejected for resources and why, and a summary.
- **AgentSession**: A team-owned record scoped to a Project: `started_by_user_id`, `started_at`, and `agent_metadata` (holds the workspace path).
- **Transcript**: A markdown file the Backend writes while the Agent runs, holding the Agent subprocess's combined stdout and stderr. Its path is stored on the Project as `transcript_path`.
- **Knowledge_Base**, **KB_Node**, **KB_Edge**, **EmbeddingService**, **EdgeBuilder**: The per-team paper graph with semantic search, as originally specified. `LLM_API_KEY` is read only by the embedding provider.
- **WorkerPool**: The interface that executes one ExperimentRun in a Workspace and returns an ExperimentOutcome. Implementations: `SubprocessWorkerPool` and `SkyPilotWorkerPool`.
- **ContainerService**: A Protocol in `app/pipeline/containers.py` for building images and running agent and worker containers. No implementation exists and nothing in the pipeline calls it (see Requirement 8).
- **Home_Feed**, **kb_add_count**: As originally specified.
- **KIRO_API_KEY**, **GITHUB_TOKEN**, **JWT_SECRET**, **DATABASE_URL**: Environment variables. `KIRO_API_KEY` authenticates the headless CLI; `GITHUB_TOKEN` is used by the Agent's `gh` and `git`; both are passed to the Agent subprocess environment only and never stored or logged.
- **API_Client**: Any HTTP client calling `/api/*` on behalf of an acting User.

## Requirements

### Requirement 1: Submit a Paper for Processing

**User Story:** As a team member, I want to submit a paper and its repository reference within my team, so that Paperstein creates a team-owned project and starts the agent.

#### Acceptance Criteria

1. WHEN an API_Client sends `POST /api/teams/{team_id}/projects` with a `name` (1 to 200 characters) and a paper source reference of 1 to 2048 characters, and the acting User is a member of the Team, THE Backend SHALL create a Project with Project_Status `submitted`, a unique identifier, Owning_Team set to that Team, and `created_by_user_id` set to the acting User, and persist it to the Database.
2. WHEN the submission contains a Repository_Reference, THE Backend SHALL persist it and associate it with the created Project's Paper.
3. WHEN the Backend creates a Project, THE Backend SHALL return a `201` status code with the Project identifier and the Project_Status, and SHALL launch the pipeline for that Project as a background task.
4. IF a submission omits both a paper source reference and a repository URL, THEN THE Backend SHALL reject the request with a `422` status code and SHALL create no Project.
5. IF a submission contains a repository URL that does not match `https://github.com/{owner}/{name}`, THEN THE Backend SHALL reject the request with a `422` status code and SHALL create no Project.
6. IF persisting the Project fails, THEN THE Backend SHALL return a `500` status code and SHALL leave no partial Project data in the Database.

### Requirement 2: Run the Agent-Driven Pipeline

**User Story:** As a team member, I want one agent to analyze, fix, run, and judge the paper's code, so that I get a cleaned repository and a verdict without driving each step.

Status model: `submitted → running → completed | failed | rejected`. Requirement 2 originally described a separate `analyzing` state; the Backend no longer analyzes anything itself.

#### Acceptance Criteria

1. WHEN the pipeline starts for a Project with Project_Status `submitted`, THE Backend SHALL stamp `pipeline_started_at` into `project_metadata` and set the Project_Status to `running` through the single status gate (`advance_status`).
2. WHILE a Project has Project_Status `running`, THE Backend SHALL create the Workspace, install the agent definition into it, mint the Agent_Token, record an AgentSession, and invoke the Agent exactly once.
3. WHEN the Agent calls `write_analysis`, THE Backend SHALL persist the given document as an Analysis_Result for the Project. (Replaces the original criterion that the Backend persists an Analysis_Result the Agent returns.)
4. IF the Agent's whole run does not finish within a configurable end-to-end wall-clock budget (default 3600 seconds), THEN THE Backend SHALL cancel the Agent, set the Project_Status to `failed`, and persist a timeout error message. This budget is independent of the per-experiment cap in Requirement 13.
5. IF the Agent run raises an error (for example `kiro-cli` is missing), THEN THE Backend SHALL set a non-terminal Project to `failed` with an error message from which the values of `KIRO_API_KEY` and `GITHUB_TOKEN` are redacted.
6. IF `KIRO_API_KEY` or `GITHUB_TOKEN` is absent or empty after the Project enters `running`, THEN THE Backend SHALL set the Project_Status to `failed`, persist an error message naming the missing variable, and SHALL NOT mint a token or invoke the Agent.
7. IF the agent definition cannot be found or copied into the Workspace, THEN THE Backend SHALL set the Project_Status to `failed` with a descriptive error message and SHALL NOT invoke the Agent.
8. WHEN the Agent run returns, IF the Project has not reached a terminal state, THEN THE Backend SHALL set the Project_Status to `failed` with a message that the run ended without a report, so that no Project stays `running`.
9. Superseded: the original criterion that a malformed Analysis_Result fails the Project. The Backend no longer receives an analysis from the Agent's return value; `write_analysis` accepts any JSON object.

### Requirement 3: Acquire the Target Repository

**User Story:** As a team member, I want the agent to work on a fork, so that the original repository is never modified.

#### Acceptance Criteria

1. WHILE a Project has Project_Status `running`, THE Agent SHALL acquire the repository with `gh` and `git` in a subdirectory of the Workspace. The Backend does not clone, fork, commit, or push, and does not change Project_Status for this step. (Supersedes the original `forking` status.)
2. THE Agent prompt SHALL instruct the Agent to keep one fork per upstream repository in the GitHub organization named by `PAPERSTEIN_GITHUB_ORG` (default `Paperstein`): reuse `<org>/<repo>` if it exists, fork with `--org` otherwise, and create a new repository in the organization when the paper has none.
3. THE Agent prompt SHALL instruct the Agent to work on the branch `paperstein/<project_id>`, to push that branch, and never to commit to or push `main`.
4. WHEN the Agent calls `write_report` with a `repo_url`, THE Backend SHALL store it on the Project and in the Report, provided it starts with `https://github.com/`; otherwise THE Backend SHALL return a tool error and change nothing.
5. IF `GITHUB_TOKEN` is absent or empty when the pipeline starts, THEN THE Backend SHALL fail the Project as in Requirement 2.6.
6. Superseded: the original criteria that the Backend persists a Repository_Reference reported by the Agent and sets a `fixing` status. The Repository_Reference now comes from the submission (Requirement 1.2).

### Requirement 4: Apply Cleanup Fixes to the Acquired Repository

**User Story:** As a team member, I want the agent to clean up the repository, so that my team receives code that installs, reads, and runs.

#### Acceptance Criteria

1. WHILE a Project has Project_Status `running`, THE Agent SHALL fix the code in its Workspace and report each change by calling `record_fix`.
2. WHEN the Agent calls `record_fix` with a category in {`dependencies`, `structure`, `documentation`, `entry_point`, `reproducibility`} and a non-empty summary of at most 500 characters, THE Backend SHALL persist a Fix_Record for the Project.
3. IF `record_fix` is called with an empty summary or a summary longer than 500 characters, THEN THE Backend SHALL return a tool error and persist nothing.
4. WHEN the Agent reports no fixes, THE Backend SHALL persist no Fix_Records and continue.
5. Superseded: the original criteria that the Backend sets `fixing` and `verifying` statuses and fails the Project when a fix operation fails. A fix is something the Agent does in its own workspace; if the Agent cannot continue it fails the run (Requirement 2) or writes a report.

### Requirement 5: Retrieve Project Status and Results

**User Story:** As a team member, I want to check my team's projects, so that I know when a cleaned repository is ready and what changed.

#### Acceptance Criteria

1. WHEN an API_Client requests `GET /api/projects/{project_id}` and the acting User is a member of the Owning_Team, THE Backend SHALL return the Project id, name, Project_Status (one of `submitted`, `running`, `completed`, `failed`, `rejected`), Visibility, and the Repository_Reference.
2. WHEN the Project has a `repo_url`, THE Backend SHALL include it.
3. WHEN the Project has Project_Status `completed`, THE Backend SHALL include its Fix_Records, returning an empty list when there are none.
4. WHEN the Project has Project_Status `failed`, THE Backend SHALL include its error message.
5. WHEN the Project has Project_Status `rejected`, THE Backend SHALL include its rejection_reason.
6. IF the Project id does not exist, THEN THE Backend SHALL return `404`.
7. IF the Project id is malformed, THEN THE Backend SHALL return `400`.
8. WHEN an API_Client requests `GET /api/teams/{team_id}/projects` as a member, THE Backend SHALL return each Project of that Team with its id, name, and Project_Status, and an empty collection when there are none. `GET /api/me/projects` lists the acting User's Projects across Teams.
9. WHEN an API_Client requests a Project it may read, THE Backend SHALL include the Report if one exists. WHEN a member requests a Project, THE Backend SHALL also include `activity` (the Agent's current-activity line) and `transcript_path`. WHEN a non-member reads a public Project, THE Backend SHALL return `null` for `activity` and `transcript_path`.

### Requirement 6: Persist Data in Postgres

**User Story:** As a developer, I want all application state in Postgres, so that the system runs the same in every environment.

#### Acceptance Criteria

1. WHEN the Backend starts, THE Backend SHALL read `DATABASE_URL`.
2. IF `DATABASE_URL` is unset or empty, THEN THE Backend SHALL fail to start with the message "DATABASE_URL required".
3. IF `DATABASE_URL` does not begin with `postgresql://`, THEN THE Backend SHALL fail to start with a message that a Postgres connection string is required.
4. WHEN the Backend persists any entity in the data model, THE Backend SHALL store it so that it is retrievable by its unique identifier.
5. IF persisting a record fails, THEN THE Backend SHALL leave no partial record and report a descriptive error.
6. THE Backend SHALL assign each Project a unique UUID.
7. WHEN the Backend creates a Project, THE Backend SHALL record `created_at` in UTC with at least one-second precision.
8. WHEN the Backend starts, THE Backend SHALL enable the `vector` extension, create any missing tables, and fail to start with a message naming the missing columns if an existing table does not match the models.

### Requirement 7: Expose a Typed HTTP API Surface

**User Story:** As a frontend developer, I want a predictable typed API under `/api/*`, so that I can build the UI against stable contracts.

#### Acceptance Criteria

1. THE Backend SHALL expose every user-facing endpoint under `/api/`. The MCP server is mounted separately at `/mcp`.
2. WHEN a request has a malformed JSON body or fails validation, THE Backend SHALL return `422` and leave no partial state.
3. THE Backend SHALL serve a machine-readable OpenAPI schema for the `/api/*` endpoints.
4. WHEN the Database is reachable, `GET /api/health` SHALL return `200` within 2 seconds.
5. IF the Database is not reachable, THEN `GET /api/health` SHALL return `503` with a descriptive message.
6. IF a request targets an undefined path under `/api/`, THEN THE Backend SHALL return `404`.
7. THE Backend SHALL serve `GET /api/config` without authentication, returning `submissions_enabled` and a `submissions_disabled_reason` (null when enabled).
8. WHEN `PAPERSTEIN_SUBMISSIONS_ENABLED` is `0`, `false`, or `no` (case-insensitive), THE Backend SHALL return `503` with the disabled-reason message for `POST /api/teams/{team_id}/projects` and SHALL create no Project, Paper, or KB_Node. THE Backend SHALL treat an unset or empty value as enabled, and IF the value is not one of `1`/`true`/`yes`/`0`/`false`/`no`, THEN THE Backend SHALL fail to start.

### Requirement 8: Isolate External Integrations Behind Interfaces

**User Story:** As a developer, I want the agent, the experiment workers, and the embedding provider behind typed interfaces, so that they are easy to test and swap.

#### Acceptance Criteria

1. THE Backend SHALL access the coding agent only through the AgentRunner interface, resolved through the provider seam in `app/pipeline/providers.py`.
2. THE Backend SHALL execute ExperimentRuns only through the WorkerPool interface, selected at startup by `WORKER_BACKEND`: `subprocess` (default) for `SubprocessWorkerPool`, `skypilot` for `SkyPilotWorkerPool`. IF `WORKER_BACKEND` has any other value, THEN THE Backend SHALL fail to start.
3. THE Backend SHALL produce Paper embeddings and KB_Edges only through the EmbeddingService and EdgeBuilder interfaces.
4. WHERE a test supplies a substitute AgentRunner, WorkerPool, or EmbeddingService, THE Backend SHALL use it for every corresponding operation.
5. The ContainerService Protocol (build image, run agent container, run worker container, teardown) is still defined and still registrable through `use_container_service`, but it has no implementation and the pipeline never calls it. It is retained as an unused seam. (Supersedes the original criterion that all container operations go through it.)
6. THE `AgentRunner.run` return value SHALL NOT carry the pipeline's results. `KiroCliAgentRunner` returns a placeholder `AgentResult`; the Project's data arrives through the MCP_Tools and its terminal state is read from the Database.

### Requirement 9: Represent Users with Credentials

**User Story:** As a user, I want to sign up and log in with a password, so that only I can act as me.

Supersedes the original "opaque auth reference" requirement. A User no longer has an `auth_reference`; authentication is implemented (see Requirement 21).

#### Acceptance Criteria

1. WHEN the Backend creates a User, THE Backend SHALL persist a unique `id`, a `name`, a unique `username`, and a bcrypt `password_hash`.
2. THE Backend SHALL NOT return a User's `password_hash` in any response.
3. WHEN the Backend records an action that creates or starts a team-owned artifact, THE Backend SHALL stamp the acting User's id on the record.
4. THE Backend SHALL permit a single User to hold Membership in more than one Team.

### Requirement 10: Manage Teams and Memberships

**User Story:** As a team leader, I want to manage who belongs to my team and with what role.

#### Acceptance Criteria

1. WHEN the Backend creates a Team (`POST /api/teams`), THE Backend SHALL persist it with a unique id, create exactly one Membership with Role `leader` for the creating User, and create the Team's Knowledge_Base.
2. THE Backend SHALL persist each Membership as a `user_id`, a `team_id`, and a Role in {`leader`, `member`}.
3. THE Backend SHALL maintain exactly one `leader` Membership per Team.
4. WHEN an API_Client renames or deletes a Team, or adds a member, THE Backend SHALL apply the change only if the acting User is the Team's leader, and SHALL otherwise return `403`. Deleting a Team cascades to its owned rows. A leader may remove any non-leader member, a non-leader may remove only themselves, and the leader cannot be removed.
5. THE Backend SHALL allow one User to be `leader` of one Team and `member` of another.
6. WHEN a Team has a single User, THE Backend SHALL represent that User as the Team's leader (a Team of one).

### Requirement 11: Own Projects by Team with Visibility and Access Control

**User Story:** As a team member, I want our projects owned by the team with controlled visibility.

#### Acceptance Criteria

1. WHEN the Backend creates a Project, THE Backend SHALL set the Owning_Team to the path Team and `created_by_user_id` to the acting User.
2. WHEN the Backend creates a Project, THE Backend SHALL set Visibility to `private`.
3. WHEN an API_Client requests a private Project and the acting User is not a member of its Owning_Team, THE Backend SHALL return `403`.
4. WHERE a Project has Visibility `public`, THE Backend SHALL allow any authenticated User to read the Project's results, which are every field except `activity` and `transcript_path` (Requirements 5.9 and 25.5).
5. WHEN an API_Client updates (`PATCH /api/projects/{id}`, `name` and/or `visibility`) or deletes (`DELETE /api/projects/{id}`) a Project, THE Backend SHALL apply the change only if the acting User is the leader of the Project's Owning_Team, and SHALL otherwise return `403`. (Narrows the original "any member" rule to the leader.) Deleting a Project cascades to its analyses, fix records, report, agent sessions, experiments, and runs.

### Requirement 12: Extract Experiments and Map Them to Repository Configs

**User Story:** As a team member, I want the paper's experiments identified and mapped to the repository's configs.

#### Acceptance Criteria

1. WHEN the Agent calls `declare_experiment` with a name, a number, and hyperparameters, THE Backend SHALL persist one Experiment for the authorized Project and return its id.
2. THE Backend SHALL persist `config_found` from the call's argument, which defaults to `true`.
3. WHEN the Agent calls `declare_experiment` with `paper_metrics` (a map of metric name to the number the paper reports), THE Backend SHALL persist it on the Experiment as `paper_metrics`. The argument is optional and defaults to an empty map.

### Requirement 13: Run Baseline and Fixed Experiments with Metrics

**User Story:** As a team member, I want experiments run on the original and the fixed code, so that their results can be compared.

#### Acceptance Criteria

1. WHEN the Agent calls `submit_experiment` with an Experiment id declared for its Project, a variant (`baseline` or `fixed`), `setup` lines, `run` lines, and a `metrics_path`, THE Backend SHALL persist a `queued` ExperimentRun carrying that RunSpec and enqueue it. THE Backend SHALL NOT accept resource settings from the Agent.
2. WHEN a run finishes, THE Backend SHALL persist its `metrics` map, status, `finished_at`, and `artifact_ref`, which is the path of a per-run log file. THE Backend SHALL NOT store log text in the Database.
3. THE Backend SHALL execute ExperimentRuns serially by default, through a single consumer of an in-process queue, so that at no instant are two runs `running`. THE Backend MAY run up to `PAPERSTEIN_PARALLEL_RUNS` runs concurrently, only with the SkyPilot worker, and SHALL refuse to start with a value above 1 under any other `WORKER_BACKEND`. A failing run SHALL NOT stop the consumer.
4. THE Backend SHALL run each ExperimentRun in the Project's Workspace under the Resource_Envelope. The queue additionally bounds each worker call by a configurable wall-clock cap (default 3600 seconds), independent of the end-to-end budget in Requirement 2.4.
5. WHEN the Agent calls `get_experiment_result` for a run of its own Project, THE Backend SHALL return the run's status, metrics, `log_path`, and the last 20 lines of the log (or null when the log is unreadable). The Backend SHALL NOT return the full log inline. A run of another Project SHALL be a tool error.
6. WHERE `WORKER_BACKEND=skypilot`, THE Backend SHALL run each ExperimentRun as a SkyPilot job against `SKYPILOT_INFRA` (for example `slurm/scholar`), with an optional GPU from `SKYPILOT_ACCELERATOR`, a time limit enforced on the cluster, and a per-run cluster that is torn down afterwards. Requirements for that path are in `.kiro/specs/skypilot-slurm`.
7. WHERE `WORKER_BACKEND=subprocess` (the default), THE Backend SHALL run each RunSpec line through a shell in the Workspace as a local subprocess. On Linux it SHALL apply the memory ceiling with `RLIMIT_AS`; on macOS the ceiling is not enforced.

### Requirement 14: Verify the Fixed Code Within Relative Tolerance

**User Story:** As a team member, I want to know whether the fixed code reproduces the original results.

#### Acceptance Criteria

1. Superseded: the original criteria that the Backend sets a `verifying` status, re-runs experiments, and retries bug fixes with a bounded count. The Backend runs no verification loop. The Agent compares metrics, debugs through `get_experiment_result`, and re-submits runs itself; the prompt tells it to compare within a small tolerance.
2. THE Backend SHALL provide `reproduced(metrics_fixed, metrics_baseline, rtol=0.02)`, which is true if and only if every baseline metric satisfies `abs(fixed - baseline) <= rtol * abs(baseline)`; a baseline metric missing from the fixed run counts as not reproduced. This function is used to classify experiments for a Report written without an Agent verdict (Requirement 16.2) and by the dev seed.
3. Superseded: the original criterion that verification concluding sets `completed`. A Project becomes `completed` when the Agent calls `write_report` (Requirement 16).

### Requirement 15: Reject Papers That Exceed the Compute Budget

**User Story:** As an operator, I want papers that need more than the deployment provides to be rejected cleanly.

#### Acceptance Criteria

1. WHEN the Agent calls `write_report` with `rejected_for_resources=true`, THE Backend SHALL record the `rejection_reason`, set the Project_Status to `rejected`, and persist the Report.
2. IF an ExperimentRun exceeds the wall-clock cap or the memory ceiling, or the worker reports a resource breach, THEN THE Backend SHALL mark the run `failed` and, if the Project is `running`, set it to `rejected` with a `rejection_reason` and persist the Report. IF the Project is already terminal, THEN THE Backend SHALL record the reason without changing the status.
3. THE Backend SHALL treat `rejected` as a terminal state distinct from `failed`, denoting a capability gap.
4. THE Backend SHALL NOT present a `rejected` Project as `failed`.

### Requirement 16: Produce a Reproduction Report

**User Story:** As a team member, I want a report of what reproduced and what did not.

#### Acceptance Criteria

1. THE Backend SHALL persist at most one Report per Project (unique on `project_id`), and SHALL write it when the Agent calls `write_report` and when a resource breach rejects the Project. A Project that ends `failed` has no Report. (Narrows the original "every terminal state".)
2. WHEN the Agent calls `write_report` with `rejected_for_resources=false`, THE Backend SHALL set the Project_Status to `completed` and record the Agent's `reproduced` and `not_reproduced` Experiment id lists and `summary` verbatim. WHEN a Report is written without an Agent verdict (a resource breach), THE Backend SHALL derive the lists with `reproduced` from the persisted runs, omitting an Experiment that has no `fixed` run or no `baseline` run.
3. WHERE a Project is `rejected`, THE Report SHALL record `rejected_for_resources=true` and the `rejection_reason`.
4. WHEN an API_Client requests a Project it may read in full, THE Backend SHALL return its Report if one exists.
5. IF `write_report` is called when the target transition is illegal from the Project's current status (for example the Project is already terminal), THEN THE Backend SHALL return a tool error and change nothing.

### Requirement 17: Gate Agent Access with a Per-Project Token

**User Story:** As a developer, I want only the agent for a project to act on that project.

The Agent now uses MCP_Tools (Requirement 22). The internal HTTP route from the first version still exists and shares the same gate.

#### Acceptance Criteria

1. THE Backend SHALL still serve `POST /api/internal/experiments`, which enqueues a run of a declared Experiment and returns `202` with the run id. It takes no RunSpec, so its runs use the pool's default command. The Agent does not call it in the current design.
2. THE Backend SHALL mint the Agent_Token when the pipeline launches (Requirement 2.2) and compare presented tokens with a constant-time comparison. A Project with no token, or a blank token, SHALL match no presented token.
3. IF the Project does not exist, THEN THE Backend SHALL return `404` on the route and a tool error from an MCP tool.
4. IF the token does not match the Project, OR the referenced Experiment is not declared for the Project, THEN THE Backend SHALL return `403` on the route and a tool error from an MCP tool.

### Requirement 18: Record Team-Owned Agent Sessions Scoped to a Project

**User Story:** As a team member, I want agent runs recorded against our team and project.

#### Acceptance Criteria

1. WHEN the pipeline launches the Agent, THE Backend SHALL persist an AgentSession with a unique id, the `project_id`, the `team_id` of the Owning_Team, `started_by_user_id` set to the submitting User, `started_at` in UTC, and `agent_metadata` containing the Workspace path.
2. THE Backend SHALL associate each AgentSession with exactly one Project.
3. WHEN an API_Client requests `GET /api/sessions/{session_id}` and is not a member of the session's Owning_Team, THE Backend SHALL return `403`. A malformed id returns `400` and an unknown id returns `404`.

### Requirement 19: Maintain a Team Knowledge Base with Semantic Search

Unchanged in intent. The implemented behavior:

#### Acceptance Criteria

1. WHEN the Backend creates a Team, THE Backend SHALL create exactly one Knowledge_Base owned by it.
2. WHEN a Project is created, THE Backend SHALL add its Paper to the Owning_Team's Knowledge_Base as a KB_Node, in the same transaction.
3. WHEN a member calls `POST /api/teams/{team_id}/knowledge/papers` with a paper source, THE Backend SHALL add the Paper as a KB_Node.
4. WHEN a member calls the same route with a `public_project_id`, THE Backend SHALL add that public Project's Paper as a KB_Node.
5. WHEN a Paper is added, THE Backend SHALL compute KB_Edges against existing nodes through the EdgeBuilder and persist them.
5a. WHEN a Paper is added to a Knowledge_Base that already holds a KB_Node for a Paper with the same normalized `source_ref` (stripped, case-folded), THE Backend SHALL NOT create another KB_Node and SHALL return the existing node.
5b. WHERE a member supplies an optional `title` (trimmed, at most 500 characters) with a `source_ref`, THE Backend SHALL store it as the new Paper's `extracted_metadata["title"]`; WHEN the request dedupes to an existing node whose Paper has no non-empty title, THE Backend SHALL set it, and THE Backend SHALL NOT overwrite an existing non-empty title.
5c. IF `title` is supplied together with `public_project_id`, THEN THE Backend SHALL reject the request with 422.
5b. WHEN the Agent calls `write_analysis` with a non-empty string `title` (or `paper_title`) in `content`, THE Backend SHALL store it as the Project's Paper `extracted_metadata["title"]` unless the Paper already has a non-empty title.
6. WHEN a member calls `POST /api/teams/{team_id}/knowledge/search`, THE Backend SHALL return KB_Nodes ranked by semantic relevance.
7. IF the acting User is not a member of the Team, THEN THE Backend SHALL return `403` on all Knowledge Base routes.
8. WHEN a member calls `GET /api/teams/{team_id}/knowledge`, THE Backend SHALL return `{nodes, edges}` for the Team's Knowledge_Base only, or empty lists when it has no KB_Nodes.
9. THE Backend SHALL return each node as `node_id`, `paper_id`, `source_ref`, `title` and `project_id`, ordered case-insensitively by `title`, or by `source_ref` when `title` is null.
10. THE Backend SHALL set `title` to the Paper's `extracted_metadata["title"]` when it is a non-empty string, else null.
11. THE Backend SHALL set `project_id` to the id of a Project of the requesting Team for the Paper, else the id of a public Project of another Team for the Paper, else null.
12. THE Backend SHALL return each edge as `id`, `source` (`src_node_id`), `target` (`dst_node_id`), `relationship` and `weight`.
13. THE Backend SHALL include `source_ref` and `title` (as above) in every search result, alongside `node_id`, `paper_id` and `score`.

### Requirement 20: Serve a Global Home Feed of Public Projects

#### Acceptance Criteria

1. WHEN an authenticated API_Client requests `GET /api/feed`, THE Backend SHALL return every Project with Visibility `public` across all Teams.
2. THE Backend SHALL rank them by `kb_add_count` descending.
3. WHEN two Projects have equal `kb_add_count`, THE Backend SHALL order the more recently created first.
4. THE Backend SHALL exclude every private Project.
5. WHEN no Project is public, THE Backend SHALL return an empty feed.
6. THE Backend SHALL include in each feed entry the owning Team's name, the Paper's extracted title (or null), the Project's creation time and its repository URL (or null), so a client can search and sort the feed.

### Requirement 21: Authenticate Users with Passwords and JWT Bearer Tokens

**User Story:** As a user, I want to sign up and log in, so that every request is made as me.

#### Acceptance Criteria

1. WHEN an API_Client calls `POST /api/users` with a `name` (1 to 200 characters), a `username` (1 to 100), and a `password` (8 to 200), THE Backend SHALL store a bcrypt hash of the password and return `201` with the User's identity.
2. IF the username is already taken, THEN THE Backend SHALL return `409`.
3. WHEN an API_Client calls `POST /api/sessions` with a correct username and password, THE Backend SHALL return a JWT Access_Token and the User's identity.
4. IF the username is unknown or the password is wrong, THEN THE Backend SHALL return `401` with the same message in both cases.
5. WHEN a request carries `Authorization: Bearer <token>` with a valid, unexpired signature, THE Backend SHALL resolve it to its User. IF the token is absent, invalid, expired, or names a User that no longer exists, THEN THE Backend SHALL return `401`.
6. IF `JWT_SECRET` is unset or empty, THEN THE Backend SHALL fail to start.
7. THE Backend SHALL provide account routes for the acting User: `GET /api/me`, `GET /api/me/teams`, `GET /api/me/projects`, `PATCH /api/me` (name), `PUT /api/me/password`, and `DELETE /api/me`.

### Requirement 22: Expose Token-Gated MCP Tools to the Agent

**User Story:** As the agent, I want a small tool surface to report everything I do, so that the Project fills in as I work.

#### Acceptance Criteria

1. THE Backend SHALL serve the MCP_Tools over streamable HTTP at `/mcp`, in-process, with the MCP app's lifespan composed into the Backend's lifespan.
2. WHEN any tool is called, THE Backend SHALL authorize the call with `agent_token` and `project_id` through the shared gate (Requirement 17), and SHALL scope every row it reads or writes to that Project.
3. THE Backend SHALL NOT accept `KIRO_API_KEY` or `GITHUB_TOKEN` in any tool argument or return them in any result.
4. WHEN the Agent calls `set_activity` with a non-blank line, THE Backend SHALL store it on the Project's `activity`. IF the line is blank, THEN THE Backend SHALL return a tool error. `activity` never changes the Project_Status.
5. THE Backend SHALL persist each tool call independently and immediately, in its own database session.
6. THE Backend SHALL write the Agent's output, line by line as it arrives, to a Transcript file, and store the file's path on the Project before the Agent starts producing output. The directory is `PAPERSTEIN_TRANSCRIPT_DIR`.

### Requirement 23: Run the Agent as a Headless Subprocess in a Per-Project Workspace

**User Story:** As an operator, I want the agent to run on the host with its own directory per project, so that no container runtime is needed.

#### Acceptance Criteria

1. THE Backend SHALL launch the Agent as `kiro-cli chat --no-interactive` with `--agent paperstein`, with the Workspace as the working directory, and with the rendered prompt as the argument.
2. THE Backend SHALL build the Workspace path only from the base directory and the Project UUID.
3. THE Backend SHALL pass `KIRO_API_KEY` and `GITHUB_TOKEN` through the subprocess environment only, and SHALL NOT write them to the Database, the Transcript header, or the prompt.
4. THE Backend SHALL render a prompt that carries the paper reference, the project id, the Agent_Token, the MCP endpoint, the Resource_Envelope (including the accelerator and whether runs are remote), the GitHub organization, and the branch name. The MCP endpoint is `PAPERSTEIN_MCP_ENDPOINT` when set.
5. THE Backend SHALL point the `paperstein` MCP server in the Workspace's copy of the agent definition at the same MCP endpoint, so that an Agent reports to the Backend that launched it.

### Requirement 24: Recover Work Interrupted by a Backend Restart

**User Story:** As an operator, I want a restart not to leave projects `running` forever.

#### Acceptance Criteria

1. WHEN the Backend starts, before the experiment queue starts, THE Backend SHALL set every ExperimentRun with status `queued` or `running` to `failed` and stamp `finished_at`.
2. WHEN the Backend starts, THE Backend SHALL move every `running` Project whose `project_metadata` has `pipeline_started_at` to `failed` through the status gate, with the error message "Interrupted: the backend restarted before this project finished."
3. THE Backend SHALL leave a `running` Project without `pipeline_started_at` unchanged, because rows written directly (the dev seed) were never launched.
4. WHEN recovery fails any run or Project, THE Backend SHALL log a warning with the counts.

### Requirement 25: Return Project Results, Experiments, and the Transcript

**User Story:** As a team member, I want to see the paper, the analysis, and each experiment's runs with a reproduced flag, so that I can judge the result without reading the database.

#### Acceptance Criteria

1. WHEN an API_Client that may read the Project requests `GET /api/projects/{project_id}`, THE Backend SHALL also return `paper_source_ref` (the Paper's source reference) and `analysis` (the Analysis_Result content, or null when none was written).
2. WHEN an API_Client that may read the Project requests it, THE Backend SHALL return `experiments[]`, each with its id, name, number, hyperparameters, `paper_metrics`, `config_found`, its `runs` (id, variant, status, metrics, `created_at`, `finished_at`), and a `reproduced` flag.
3. THE Backend SHALL set an Experiment's `reproduced` flag from the Report: true when the Experiment id is in `reproduced`, false when it is in `not_reproduced`, and null when there is no Report or the id is in neither list. Experiments are ordered by number then name, and each Experiment's runs by `created_at`.
4. WHEN a member requests `GET /api/projects/{project_id}/transcript`, THE Backend SHALL return `path`, `content` (at most the last 200,000 bytes of the Transcript file, decoded as UTF-8), and `truncated` (true when the file was longer). IF the Project has no `transcript_path` or the file is missing, THEN THE Backend SHALL return `404`. IF the acting User is not a member of the Owning_Team, THEN THE Backend SHALL return `403`. A malformed id returns `400`.
4a. WHERE a stored copy of the Project's transcript exists in the Database (`project_transcript`, written by `python -m app.import_transcripts`), THE Backend SHALL serve it instead of the file, under the same member-only rule and 200,000-byte limit, so a hosted deployment without the Agent's files still returns transcripts. WHEN a Project or its Team is deleted, THE Backend SHALL delete its stored transcript.
5. WHEN a non-member reads a public Project, THE Backend SHALL return the same `paper_source_ref`, `analysis`, `experiments[]`, `fix_records`, `report`, `repo_url`, `error_message`, and `rejection_reason` as it returns to a member, and SHALL NOT return `activity` or `transcript_path`.
