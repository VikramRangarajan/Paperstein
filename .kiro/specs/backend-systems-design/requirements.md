# Requirements Document

## Introduction

This document specifies the requirements for the backend systems design of Paperstein, a hackathon-scale service that takes an academic paper (and/or its associated code repository), hands it to an autonomous coding agent that reads the paper, acquires a repository, and fixes the code, then reproduces the paper's experiments and verifies that the fixed code still reproduces the original results within tolerance. The output is a cleaned-up repository plus a persisted Report describing which experiments reproduced, which did not, and — when the paper could not run on the demo deployment — that it was rejected for lack of compute resources.

The coding Agent owns all paper analysis and all repository/git work. There is no separate LLM service and no separate repository service: the Agent reads the paper and produces the Analysis_Result as its first step, acquires or creates a repository via `gh` and `git` inside its own per-project container, fixes the code, and reports each change back to the Backend. The Agent authenticates with `KIRO_API_KEY` and uses `GITHUB_TOKEN` for its `gh`/`git` operations. The Backend never forks, clones, commits, or pushes; it persists the records the Agent reports.

The specification is organized around a higher-level ownership model. The ownership and access boundary is the Team; the actor is the User. Every valuable artifact — projects, analysis results, fix records, experiments, experiment runs, reports, agent sessions, and the knowledge base — is owned by a Team. A User belongs to many Teams and acts within the context of one Team at a time. Access is determined by whether the acting User is a member of the owning Team (and, for leader-only actions, the Team's leader). Attribution — which User performed an action — is recorded as a User reference stamped on the created record.

The former "Job" concept is folded into the Project. A Project is created once per paper, is owned by a Team, and carries the lifecycle state machine (`submitted` → `analyzing` → `forking` → `fixing` → `verifying` → `completed`/`failed`/`rejected`) that previously lived on the Job. Analysis results, fix records, experiments, experiment runs, reports, and agent sessions all associate to a Project. The pipeline extracts the paper's experiments, runs them on both the acquired (baseline) and fixed code, and verifies that each compared metric is reproduced within a relative tolerance. A `rejected` terminal state denotes a capability gap — the reproduction is possible in principle but needs more than the CPU-only demo deployment can provide (a GPU, too much memory, or too much wall-clock time) — and is distinct from `failed` (an error); it carries a rejection_reason.

There is no project forking or reuse: a Project has no source project reference and no fork count, and there is no reuse endpoint. What a User does with a public Project is add its Paper to their own team's Knowledge_Base and view the public Project's cleaned repository URL. Public Projects are discoverable through a global home feed, which ranks them by the number of distinct teams that have added the project's Paper to their Knowledge_Base.

The scope of this specification covers the persistent data model (users, teams, memberships, projects, papers, repository references, analysis results, fix records, agent sessions, experiments, experiment runs, reports, and the per-team knowledge base), the HTTP API surface exposed under `/api/*`, and the backend architecture that coordinates the analyze → acquire → fix → verify → report pipeline. The backend is built on Python 3.14, FastAPI, Uvicorn, and SQLModel, backed by Postgres in every environment via `DATABASE_URL`. The coding Agent runs as Kiro CLI headless mode behind a thin typed interface, authenticated by `KIRO_API_KEY`, and is substitutable in tests; the container runtime and experiment workers are likewise isolated behind interfaces. The Knowledge_Base is a lower-priority capability for this hackathon but its acceptance criteria are specified precisely.

Authentication is opaque for this specification: a User carries an opaque external auth reference, and no auth provider, token, or session is modeled. Full authentication wiring and a personal per-user knowledge base are noted as future extensions and are explicit non-goals here. Other non-goals: frontend implementation, deployment pipelines, durable pipeline state (the orchestrator and experiment queue are in-process), and the specific prompt engineering or fix heuristics used by the Agent beyond their inputs and outputs.

## Glossary

- **Backend**: The FastAPI application that exposes the `/api/*` HTTP surface, persists data to Postgres, and coordinates the analyze → acquire → fix → verify → report pipeline.
- **User**: A persisted actor identified by a unique identifier (`uid`), a name, and an opaque external auth reference. A User belongs to many Teams. The User is the unit of attribution, never of ownership.
- **Auth_Reference**: The opaque external auth subject associated with a User. Its internal structure is not modeled by the Backend; it is treated as an opaque value.
- **Team**: The ownership and access boundary. A Team owns Projects and exactly one Knowledge_Base, and has one or more members. A solo User is represented as a Team of one.
- **Membership**: A persisted association between a User and a Team carrying a Role. The same User may hold `leader` in one Team and `member` in another because the Role lives on the Membership.
- **Role**: The authority a Membership grants, one of: `leader`, `member`. Each Team has exactly one Membership with Role `leader`.
- **Owning_Team**: The Team that owns a given artifact (Project, Analysis_Result, Fix_Record, AgentSession, Experiment, ExperimentRun, Report, or Knowledge_Base).
- **Agent** (also **AgentRunner**): The autonomous coding agent (Kiro CLI headless mode behind the AgentRunner interface) that reads the paper and produces the Analysis_Result, acquires or creates a repository via `gh` and `git`, fixes the code, and reports results — all inside a per-project container. The Agent authenticates with `KIRO_API_KEY` and uses `GITHUB_TOKEN` for its `gh`/`git` operations. AgentRunner is the typed interface behind which the Agent runs; it is substitutable by a fake in tests.
- **Project**: A team-owned unit of work created once per Paper. A Project holds an identifier, a name, an associated Paper, metadata, a Visibility, a `created_by_user_id` attribution reference, an optional acquired repository URL, and the Project_Status lifecycle. Analysis_Result, Fix_Records, Experiments, ExperimentRuns, a Report, and AgentSessions associate to a Project. The Project replaces the former Job concept.
- **Project_Status**: The lifecycle state of a Project, one of: `submitted`, `analyzing`, `forking`, `fixing`, `verifying`, `completed`, `failed`, `rejected`.
- **Visibility**: The discoverability of a Project, one of: `public`, `private`. Public Projects appear in the Home_Feed and expose their cleaned repository URL; private Projects do not.
- **rejection_reason**: A persisted human-readable description of the capability gap that caused a Project to reach the `rejected` state (for example, that the experiments require a GPU, or that an experiment run exceeded the configured wall-clock timeout or memory ceiling). Distinct from an error message.
- **Paper**: A persisted record of the academic paper, including a source reference (URL or uploaded reference) — the arXiv source archive (e-print zip/tarball) where applicable — extracted metadata, and an optional Repository_Reference.
- **Repository_Reference**: A persisted record identifying a source code repository by its host URL, owner, and name.
- **Analysis_Result**: A persisted record holding the structured output the Agent produces when it reads the paper, describing what the code is intended to do and what the repository should contain.
- **Fix_Record**: A persisted record describing a single cleanup change the Agent reports for the acquired repository, associated with a Project, including a category and a human-readable summary.
- **Experiment**: A persisted record of a single paper-declared experiment associated with a Project, holding a name or number, hyperparameters, and whether a matching repository config was found (config_found).
- **ExperimentRun**: A persisted record of one execution of an Experiment, holding a variant (`baseline` for the acquired code or `fixed` for the reproduced code), a mapping of named metrics to numeric values, a status, and an artifact/stdout reference.
- **Report**: A persisted per-Project summary of which Experiments reproduced and which did not (derived from the per-metric ExperimentRun comparisons), the cleaned repository URL, and — when the Project was rejected — that it was rejected for resources together with the rejection_reason.
- **AgentSession**: A team-owned record scoped to a Project, holding a `session_id`, the owning `project_id` and `team_id`, a `started_by_user_id` attribution reference, a start datetime, and `agent_metadata` describing the coding-agent run.
- **Knowledge_Base**: The single per-team graph whose nodes are Papers and whose edges are identified relationships between Papers, backed by semantic search / RAG. Populated from the Papers in the Team's Projects, Papers a member manually adds, and the Papers of public Projects a member references.
- **KB_Node**: A Paper represented as a node in a Knowledge_Base.
- **KB_Edge**: An identified relationship between two Papers represented as an edge in a Knowledge_Base, derived from authors, keywords, and/or semantic embeddings.
- **EmbeddingService**: The isolated interface and its provider implementation that produces vector embeddings of Paper text for the Knowledge_Base. Its provider and model are read from the environment; the provider may need `LLM_API_KEY`, which may be unused depending on the provider.
- **EdgeBuilder**: The isolated interface that computes candidate KB_Edges between a newly added Paper and existing Papers from authors, keywords, and/or semantic embeddings.
- **ContainerService**: The isolated interface that builds images and runs the per-project Agent container and the per-experiment worker containers against the host Docker runtime; substitutable by a fake in tests.
- **WorkerPool**: The isolated interface that executes an ExperimentRun in a worker container under the configured resource caps; substitutable by a fake in tests.
- **Home_Feed**: A global, unowned query over all Projects with Visibility `public`, ranked primarily by kb_add_count with recency as a tiebreaker.
- **kb_add_count**: For a public Project, the number of distinct Teams that have added the Project's Paper to their Knowledge_Base. Used to rank the Home_Feed.
- **Database**: The Postgres instance reached through the `DATABASE_URL` environment variable.
- **DATABASE_URL**: The environment variable holding the Postgres connection string in the form `postgresql://...`.
- **KIRO_API_KEY**: The environment variable holding the credential the Agent uses to authenticate the Kiro CLI headless runtime.
- **GITHUB_TOKEN**: The environment variable holding the credential the Agent uses for its `gh` and `git` operations inside its container.
- **LLM_API_KEY**: The environment variable holding the credential the Knowledge_Base EmbeddingService provider may need. It is not a pipeline credential and may be unused depending on the chosen embedding provider.
- **API_Client**: Any HTTP client (such as the frontend) that calls the `/api/*` surface on behalf of an acting User.

## Requirements

### Requirement 1: Submit a Paper for Processing

**User Story:** As a team member, I want to submit a paper and its repository reference within my team, so that Paperstein creates a team-owned project and begins analyzing and fixing the code.

#### Acceptance Criteria

1. WHEN an API_Client sends a submission request containing a paper source reference between 1 and 2048 characters within the context of a Team, THE Backend SHALL create a Project with Project_Status `submitted`, a unique identifier, Owning_Team set to that Team, and `created_by_user_id` set to the acting User, and persist the Project to the Database.
2. WHEN the Backend creates a Project from a submission request containing a Repository_Reference, THE Backend SHALL persist the Repository_Reference and associate the Repository_Reference with the created Project.
3. WHEN the Backend creates a Project, THE Backend SHALL return a `201` status code with the Project identifier and the Project_Status in the response.
4. IF a submission request omits both a paper source reference and a Repository_Reference, THEN THE Backend SHALL reject the request with a `422` status code and a descriptive error message, and SHALL create no Project.
5. IF a submission request contains a repository URL that does not match the pattern `https://github.com/{owner}/{name}`, THEN THE Backend SHALL reject the request with a `422` status code and a descriptive error message, and SHALL create no Project.
6. IF persisting the Project fails, THEN THE Backend SHALL return a `500` status code and SHALL leave no partial Project data in the Database.

### Requirement 2: Analyze the Paper with the Agent

**User Story:** As a team member, I want Paperstein's coding agent to read the paper and analyze it, so that the cleanup and reproduction are informed by what the code is supposed to do.

#### Acceptance Criteria

1. WHEN a Project with Project_Status `submitted` whose paper source reference is persisted enters processing, THE Backend SHALL set the Project_Status to `analyzing` and persist the change to the Database.
2. WHILE a Project has Project_Status `analyzing`, THE Backend SHALL invoke the Agent to read the paper source archive associated with the Project and produce an Analysis_Result as the Agent's first step.
3. WHEN the Agent returns an Analysis_Result for a Project, THE Backend SHALL persist the Analysis_Result associated with the Project.
4. IF the Agent's end-to-end run (analysis, repository acquisition, and fixup together) does not complete within a configurable agent wall-clock budget with a default of 1 hour (3600 seconds), THEN THE Backend SHALL set the Project_Status to `failed` and persist a timeout error message associated with the Project. This agent-pipeline budget is independent of the per-experiment wall-clock cap in Requirement 13.
5. IF the Agent returns an Analysis_Result that is malformed or incomplete, THEN THE Backend SHALL set the Project_Status to `failed` and persist an error message associated with the Project, and SHALL persist no Analysis_Result.
6. IF the `KIRO_API_KEY` environment variable is absent or empty when the pipeline starts, THEN THE Backend SHALL set the Project_Status to `failed` and persist an error message associated with the Project, and SHALL NOT invoke the Agent.

### Requirement 3: Acquire the Target Repository

**User Story:** As a team member, I want Paperstein's agent to acquire a repository before changing anything, so that the original source repository is never modified.

#### Acceptance Criteria

1. WHEN a Project completes analysis successfully, THE Backend SHALL set the Project_Status to `forking` and persist the change to the Database.
2. WHILE a Project has Project_Status `forking`, THE Backend SHALL have the Agent acquire a repository via `gh` and `git` inside the Agent's container following the decision tree: WHERE the paper links a repository, clone it; WHERE no repository is linked, search online and clone a repository if one is found; WHERE no repository exists, create a new repository and scaffold it; WHERE the linked source repository is private, create a new private repository and copy the files into it.
3. WHEN the Agent reports the acquired repository, THE Backend SHALL persist the acquired repository URL on the Project, persist a Repository_Reference for any source repository the Agent acted on, and set the Project_Status to `fixing`.
4. IF the Agent reports that the repository-acquisition step failed, THEN THE Backend SHALL set the Project_Status to `failed`, persist an error message that includes the reported cause, and leave the original source repository unmodified.
5. IF the `GITHUB_TOKEN` environment variable is absent or empty when repository acquisition begins, THEN THE Backend SHALL set the Project_Status to `failed`, persist an error message associated with the Project, and SHALL NOT invoke the Agent's repository-acquisition step.

### Requirement 4: Apply Cleanup Fixes to the Acquired Repository

**User Story:** As a team member, I want Paperstein's agent to clean up the acquired repository, so that my team receives code that installs, reads, and runs.

#### Acceptance Criteria

1. WHEN a Project completes repository acquisition successfully, THE Backend SHALL set the Project_Status to `fixing` and persist the change to the Database.
2. WHILE a Project has Project_Status `fixing`, THE Backend SHALL have the Agent fix the acquired code in the Agent's container and report each change, informed by the Analysis_Result associated with the Project.
3. WHEN the Agent reports a cleanup change, THE Backend SHALL persist a Fix_Record associated with the Project containing a category in the set {`dependencies`, `structure`, `documentation`, `entry_point`, `reproducibility`} and a non-empty summary of at most 500 characters.
4. WHEN the Agent reports that fixup is complete, THE Backend SHALL advance the Project through verification and set the Project_Status to `verifying` and persist the change to the Database.
5. WHEN the Agent reports zero applicable cleanup changes, THE Backend SHALL persist zero Fix_Records for the Project and continue the pipeline.
6. IF a fix operation fails, THEN THE Backend SHALL set the Project_Status to `failed`, retain the Fix_Records already persisted for the Project, and persist an error message that indicates which fix operation failed.

### Requirement 5: Retrieve Project Status and Results

**User Story:** As a team member, I want to check the status and results of my team's projects, so that I know when a cleaned-up repository is ready and what was changed.

#### Acceptance Criteria

1. WHEN an API_Client requests a Project by its identifier and the acting User is a member of the Project's Owning_Team, THE Backend SHALL return the Project identifier, the Project_Status (one of `submitted`, `analyzing`, `forking`, `fixing`, `verifying`, `completed`, `failed`, `rejected`), and the associated Repository_Reference within 2 seconds.
2. WHEN the Backend returns a Project that has an acquired repository URL present, THE Backend SHALL include the acquired repository URL in the response.
3. WHEN an API_Client requests a Project that has Project_Status `completed`, THE Backend SHALL include the list of Fix_Records associated with the Project in the response, returning an empty list when the Project has no Fix_Records.
4. WHEN an API_Client requests a Project that has Project_Status `failed`, THE Backend SHALL include the persisted error message associated with the Project in the response.
5. WHEN an API_Client requests a Project that has Project_Status `rejected`, THE Backend SHALL include the persisted rejection_reason associated with the Project in the response.
6. IF an API_Client requests a Project identifier that does not exist in the Database, THEN THE Backend SHALL return a `404` status code and SHALL leave the Database unmodified.
7. IF an API_Client requests a malformed Project identifier, THEN THE Backend SHALL return a `400` status code with a descriptive error message.
8. WHEN an API_Client requests the collection of Projects, THE Backend SHALL return each Project owned by a Team of which the acting User is a member with its identifier and Project_Status, and SHALL return an empty collection when no such Project exists.

### Requirement 6: Persist Data in Postgres

**User Story:** As a developer, I want all application state stored in Postgres, so that the system runs identically across every environment.

#### Acceptance Criteria

1. WHEN the Backend starts, THE Backend SHALL read the Database connection string from the `DATABASE_URL` environment variable.
2. IF the `DATABASE_URL` environment variable is unset or empty when the Backend starts, THEN THE Backend SHALL fail to start and report the error message "DATABASE_URL required".
3. IF the `DATABASE_URL` environment variable does not begin with `postgresql://` when the Backend starts, THEN THE Backend SHALL fail to start and report an error message stating that a Postgres connection string is required.
4. WHEN the Backend persists a User, Team, Membership, Project, Paper, Repository_Reference, Analysis_Result, Fix_Record, AgentSession, Experiment, ExperimentRun, Report, Knowledge_Base, KB_Node, or KB_Edge, THE Backend SHALL store the record in the Database so that the record is retrievable by its unique identifier.
5. IF persisting a record fails, THEN THE Backend SHALL leave no partial record in the Database, leave previously persisted records unchanged, and report a descriptive error message.
6. THE Backend SHALL assign each Project a unique identifier distinct from the identifier of every other Project.
7. WHEN the Backend creates a Project, THE Backend SHALL record the Project creation timestamp in UTC with a precision of at least one second.

### Requirement 7: Expose a Typed HTTP API Surface

**User Story:** As a frontend developer, I want a predictable typed API under `/api/*`, so that I can integrate the UI against stable contracts.

#### Acceptance Criteria

1. THE Backend SHALL expose all application endpoints under the `/api/` path prefix.
2. WHEN an API_Client sends a request with a malformed JSON body, THE Backend SHALL return a `422` status code with a descriptive error message and SHALL leave no partial state in the Database.
3. THE Backend SHALL return a machine-readable OpenAPI schema describing the path, method, request shape, and response shape of every `/api/*` endpoint.
4. WHEN an API_Client requests the health check endpoint while the Database connection is reachable, THE Backend SHALL return a `200` status code within 2 seconds.
5. IF the Database connection is not reachable when an API_Client requests the health check endpoint, THEN THE Backend SHALL return a `503` status code with a descriptive error message.
6. IF an API_Client requests a path under `/api/` that is not a defined endpoint, THEN THE Backend SHALL return a `404` status code.

### Requirement 8: Isolate External Integrations Behind Interfaces

**User Story:** As a developer, I want the coding agent, the container runtime, the experiment workers, and the embedding provider behind typed interfaces, so that they are easy to test and swap.

#### Acceptance Criteria

1. THE Backend SHALL access the coding agent only through the AgentRunner interface.
2. THE Backend SHALL build images and run Agent and worker containers only through the ContainerService interface, and SHALL execute ExperimentRuns only through the WorkerPool interface.
3. THE Backend SHALL produce Paper embeddings and compute KB_Edges only through the EmbeddingService and EdgeBuilder interfaces.
4. WHERE a test configuration supplies a substitute AgentRunner, THE Backend SHALL use the substitute for every access to the coding agent.
5. WHERE a test configuration supplies a substitute ContainerService, THE Backend SHALL use the substitute for every container operation.
6. WHERE a test configuration supplies a substitute WorkerPool, THE Backend SHALL use the substitute for every ExperimentRun execution.
7. WHERE a test configuration supplies a substitute EmbeddingService, THE Backend SHALL use the substitute for every embedding operation.
8. WHEN the Agent completes a run successfully, THE AgentRunner SHALL return a structured result containing an Analysis_Result, the acquired repository URL, the extracted Experiments, and the reported Fix_Records.
9. IF the Agent cannot complete a run, THEN THE AgentRunner SHALL return a structured result carrying an error message or, for a capability gap, a rejection_reason, and SHALL produce no partial Analysis_Result.

### Requirement 9: Represent Users with Opaque Auth Identity

**User Story:** As a developer, I want users modeled with an opaque external auth reference, so that the system can attribute actions without coupling to an auth provider during the hackathon.

#### Acceptance Criteria

1. WHEN the Backend creates a User, THE Backend SHALL persist the User with a unique `uid`, a name, and an Auth_Reference, and assign a `uid` distinct from the `uid` of every other User.
2. THE Backend SHALL treat the Auth_Reference as an opaque value and SHALL NOT model an auth provider, token, or session.
3. WHEN the Backend records an action that creates or starts a team-owned artifact, THE Backend SHALL stamp the acting User identifier on the record as attribution.
4. THE Backend SHALL permit a single User to hold Membership in more than one Team.

### Requirement 10: Manage Teams and Memberships

**User Story:** As a team leader, I want to manage who belongs to my team and with what role, so that the right people have access to our team's projects and knowledge base.

#### Acceptance Criteria

1. WHEN the Backend creates a Team, THE Backend SHALL persist the Team with a unique identifier and create exactly one Membership with Role `leader` for the creating User.
2. THE Backend SHALL persist each Membership as an association of a `user_id`, a `team_id`, and a Role in the set {`leader`, `member`}.
3. THE Backend SHALL maintain exactly one Membership with Role `leader` for each Team.
4. WHERE an API_Client requests a Membership change for a Team, THE Backend SHALL apply the change only when the acting User holds Role `leader` in that Team, and SHALL otherwise reject the request with a `403` status code.
5. THE Backend SHALL allow a single User to hold Role `leader` in one Team and Role `member` in another Team through separate Memberships.
6. WHEN the Backend creates a Team for a single User with no other members, THE Backend SHALL represent that User as a Team of one with that User holding Role `leader`.

### Requirement 11: Own Projects by Team with Visibility and Access Control

**User Story:** As a team member, I want our projects owned by the team with controlled visibility, so that only our team can see private work while public work is shareable.

#### Acceptance Criteria

1. WHEN the Backend creates a Project, THE Backend SHALL set the Owning_Team to the acting User's current Team and set `created_by_user_id` to the acting User.
2. WHEN the Backend creates a Project, THE Backend SHALL set the Project Visibility to a value in the set {`public`, `private`}, defaulting to `private` when no Visibility is supplied.
3. WHEN an API_Client requests a private Project, THE Backend SHALL return the Project only when the acting User is a member of the Project's Owning_Team, and SHALL otherwise return a `403` status code.
4. WHERE a Project has Visibility `public`, THE Backend SHALL allow any acting User to read the Project.
5. WHEN an API_Client requests to modify a Project, THE Backend SHALL apply the modification only when the acting User is a member of the Project's Owning_Team, and SHALL otherwise reject the request with a `403` status code.

### Requirement 12: Extract Experiments and Map Them to Repository Configs

**User Story:** As a team member, I want Paperstein to identify the paper's experiments and map them to the repository's configs, so that the right experiments can be run and compared.

#### Acceptance Criteria

1. WHEN the Agent analyzes the paper, THE Backend SHALL persist one Experiment per paper-declared experiment associated with the Project, each with its name or number and its hyperparameters.
2. WHEN the Agent maps the paper's experiments to the acquired repository, THE Backend SHALL record for each Experiment whether a matching config was found by persisting a `config_found` value on the Experiment.
3. WHERE an Experiment has `config_found` set to true, THE Backend SHALL treat that Experiment as eligible for baseline runs.

### Requirement 13: Run Baseline and Fixed Experiments with Metrics

**User Story:** As a team member, I want experiments run on both the original and fixed code, so that their results can be compared.

#### Acceptance Criteria

1. THE Backend SHALL execute ExperimentRuns of variant `baseline` on the acquired code and ExperimentRuns of variant `fixed` on the reproduced code.
2. WHEN the Backend records an ExperimentRun, THE Backend SHALL capture a mapping of metric names to numeric values, a status, and an artifact or stdout reference on the ExperimentRun.
3. THE Backend SHALL execute ExperimentRuns strictly sequentially on the single CPU node such that at no instant are two ExperimentRuns executing at once.
4. THE Backend SHALL bound each ExperimentRun by a configurable per-experiment wall-clock timeout with a default of 1 hour (3600 seconds) and a configurable memory ceiling. This per-experiment wall-clock cap is independent of the agent-pipeline wall-clock budget in Requirement 2.

### Requirement 14: Verify the Fixed Code Within Relative Tolerance

**User Story:** As a team member, I want the fixed code verified against the original results, so that I know the cleanup preserved the paper's reported outcomes.

#### Acceptance Criteria

1. WHEN the baseline ExperimentRuns finish and fixup completes, THE Backend SHALL set the Project_Status to `verifying` and re-run the smaller Experiments on the fixed code.
2. WHEN the Backend compares a `fixed` ExperimentRun to its `baseline` counterpart, THE Backend SHALL mark the Experiment reproduced if and only if every compared metric satisfies `abs(fixed - baseline) <= rtol * abs(baseline)` for a configurable relative tolerance `rtol` with a default of `0.02`.
3. IF a verification comparison fails and retries remain, THEN THE Backend SHALL let the Agent fix the introduced bug and re-run the affected Experiments, bounded by a configured maximum retry count.
4. WHEN verification concludes with all compared metrics within tolerance or retries exhausted without an unrecoverable error, THE Backend SHALL set the Project_Status to `completed` and persist the change to the Database.

### Requirement 15: Reject Papers That Exceed Demo Resources

**User Story:** As a cost-constrained operator, I want papers that need more than the demo deployment can provide to be cleanly rejected, so that they do not fail or hang.

#### Acceptance Criteria

1. IF the Agent determines during analysis that the experiments require a GPU or are otherwise too heavy for the CPU-only demo deployment, THEN THE Backend SHALL set the Project_Status to `rejected` and persist a rejection_reason associated with the Project.
2. IF an ExperimentRun exceeds the configurable per-experiment wall-clock cap (default 1 hour, 3600 seconds) or the configurable memory ceiling of Requirement 13, THEN THE Backend SHALL set the Project_Status to `rejected` and persist a rejection_reason associated with the Project.
3. THE Backend SHALL treat `rejected` as a terminal state distinct from `failed` that denotes a capability gap rather than an error.
4. THE Backend SHALL NOT present a `rejected` Project as `failed`.

### Requirement 16: Produce a Reproduction Report

**User Story:** As a team member, I want a report of what reproduced and what did not, so that I can see the outcome of the pipeline at a glance.

#### Acceptance Criteria

1. WHEN a Project reaches a terminal state, THE Backend SHALL persist exactly one Report associated with the Project.
2. WHEN the Backend persists a Report, THE Backend SHALL record which Experiments reproduced and which did not, derived from the per-metric ExperimentRun comparisons, together with the cleaned repository URL.
3. WHERE a Project reached the `rejected` state, THE Backend SHALL record in the Report that the Project was rejected for resources together with the rejection_reason.
4. WHEN an API_Client requests a Project's Report through the `/api/*` surface, THE Backend SHALL return the persisted Report.

### Requirement 17: Expose a Per-Project Internal Experiment-Submission Endpoint

**User Story:** As a developer, I want the agent to submit experiment runs securely, so that only the agent for a given project can enqueue that project's declared experiments.

#### Acceptance Criteria

1. THE Backend SHALL expose an internal `/api/*` endpoint through which the Agent enqueues ExperimentRuns.
2. THE Backend SHALL gate the internal experiment-submission endpoint by a per-project agent token minted when that Project's Agent container launches.
3. WHEN the Agent submits an experiment through the internal endpoint with a token that matches the Project, THE Backend SHALL enqueue only ExperimentRuns for Experiments already declared for that specific Project.
4. IF the submitted token does not match the Project, OR the referenced experiment is not declared for the Project, THEN THE Backend SHALL reject the request with a `403` status code.

### Requirement 18: Record Team-Owned Agent Sessions Scoped to a Project

**User Story:** As a team member, I want coding-agent sessions recorded against our team and project, so that we can track and attribute the work the Agent performed.

#### Acceptance Criteria

1. WHEN the Backend starts an AgentSession, THE Backend SHALL persist the AgentSession with a unique `session_id`, the `project_id` of the scoped Project, the `team_id` of the Project's Owning_Team, a `started_by_user_id` set to the acting User, and a `started_at` datetime recorded in UTC.
2. THE Backend SHALL associate each AgentSession with exactly one Project.
3. WHEN an API_Client requests an AgentSession, THE Backend SHALL return the AgentSession only when the acting User is a member of the AgentSession's Owning_Team, and SHALL otherwise return a `403` status code.
4. WHEN the Backend persists an AgentSession, THE Backend SHALL persist the `agent_metadata` describing the coding-agent run associated with the AgentSession.

### Requirement 19: Maintain a Team Knowledge Base with Semantic Search

**User Story:** As a team member, I want a knowledge base of our papers and their relationships, so that I can semantically search across our team's research and see how papers relate.

#### Acceptance Criteria

1. WHEN the Backend creates a Team, THE Backend SHALL create exactly one Knowledge_Base owned by that Team.
2. WHEN a Paper becomes associated with a Project owned by a Team, THE Backend SHALL add the Paper as a KB_Node to that Team's Knowledge_Base.
3. WHEN a member of a Team manually adds a Paper to the Team's Knowledge_Base, THE Backend SHALL add the Paper as a KB_Node to that Team's Knowledge_Base.
4. WHEN a member of a Team adds a public Project's Paper to the Team's Knowledge_Base by referencing the public Project, THE Backend SHALL add that Paper as a KB_Node to that Team's Knowledge_Base and SHALL allow the member to view the public Project's cleaned repository URL.
5. WHEN the Backend adds a Paper to a Knowledge_Base, THE Backend SHALL compute KB_Edges between the added Paper and the existing Papers derived from authors, keywords, and/or semantic embeddings, and persist each identified relationship as a KB_Edge between the two KB_Nodes.
6. WHEN an API_Client submits a semantic search query against a Team's Knowledge_Base and the acting User is a member of that Team, THE Backend SHALL return KB_Nodes ranked by semantic relevance to the query.
7. IF an API_Client submits a semantic search query against a Knowledge_Base owned by a Team of which the acting User is not a member, THEN THE Backend SHALL reject the request with a `403` status code.

### Requirement 20: Serve a Global Home Feed of Public Projects

**User Story:** As a user, I want a home feed of popular public projects, so that I can discover reproductions that other teams found worth adding to their knowledge bases.

#### Acceptance Criteria

1. WHEN an API_Client requests the Home_Feed, THE Backend SHALL return every Project with Visibility `public` across all Teams.
2. WHEN the Backend returns the Home_Feed, THE Backend SHALL rank the Projects in descending order of kb_add_count, where kb_add_count is the number of distinct Teams that have added the Project's Paper to their Knowledge_Base.
3. WHEN two Projects in the Home_Feed have equal kb_add_count, THE Backend SHALL order the Projects with the more recently created Project first.
4. THE Backend SHALL exclude every Project with Visibility `private` from the Home_Feed.
5. WHEN no Project has Visibility `public`, THE Backend SHALL return an empty Home_Feed.
