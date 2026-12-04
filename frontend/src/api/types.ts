/**
 * TypeScript mirror of the Paperstein backend's request/response contract.
 *
 * Every shape here matches a Pydantic model in `backend/app/routes/*.py` and
 * the `Literal` value sets in `backend/app/models.py`. UUIDs and datetimes
 * cross the wire as strings. Keep this module as the single source of the
 * contract so the client and views never hand-roll field names.
 */

export type UUID = string;

// Literal value sets from app/models.py.
export type Role = "leader" | "member";
export type Visibility = "public" | "private";
export type ProjectStatus = "submitted" | "running" | "completed" | "failed" | "rejected";
export type FixCategory =
  | "dependencies"
  | "structure"
  | "documentation"
  | "entry_point"
  | "reproducibility";
export type RunVariant = "baseline" | "fixed";

// POST /api/teams
export interface TeamCreationRequest {
  name: string;
}
export interface TeamCreationResponse {
  id: UUID;
  name: string;
  membership_id: UUID;
}

// POST /api/teams/{team_id}/projects
export interface ProjectSubmissionRequest {
  name: string;
  source_ref?: string;
  repository_url?: string;
}
export interface ProjectSubmissionResponse {
  id: UUID;
  status: ProjectStatus;
}

// GET /api/projects/{project_id}
export interface RepositoryReferenceResponse {
  id: UUID;
  host_url: string;
  owner: string;
  name: string;
}
export interface FixRecordResponse {
  id: UUID;
  category: string;
  summary: string;
}
export interface ReportResponse {
  id: UUID;
  reproduced: UUID[];
  not_reproduced: UUID[];
  repo_url: string | null;
  rejected_for_resources: boolean;
  rejection_reason: string | null;
  summary: string;
}
export interface ExperimentRun {
  id: UUID;
  variant: RunVariant;
  status: string;
  metrics: Record<string, number>;
  created_at: string;
  finished_at: string | null;
}
export interface Experiment {
  id: UUID;
  name: string;
  number: number;
  hyperparameters: Record<string, unknown>;
  config_found: boolean;
  paper_metrics: Record<string, number>;
  reproduced: boolean | null;
  // Ordered oldest first.
  runs: ExperimentRun[];
}
export interface ProjectDetailResponse {
  id: UUID;
  name: string;
  status: ProjectStatus;
  visibility: Visibility;
  repository_reference: RepositoryReferenceResponse | null;
  repo_url: string | null;
  fix_records: FixRecordResponse[] | null;
  error_message: string | null;
  rejection_reason: string | null;
  report: ReportResponse | null;
  // Team-private; null for non-members.
  activity: string | null;
  transcript_path: string | null;
  paper_source_ref: string;
  analysis: Record<string, unknown> | null;
  // Always present, possibly empty.
  experiments: Experiment[];
  // True only for the owning team's leader (who may edit/delete the project).
  can_manage: boolean;
}

// GET /api/projects/{project_id}/transcript (403 non-member, 404 none)
export interface TranscriptResponse {
  path: string;
  content: string;
  truncated: boolean;
}

// GET /api/teams/{team_id}/projects
export interface ProjectSummaryResponse {
  id: UUID;
  name: string;
  status: ProjectStatus;
}

// GET /api/feed
export interface FeedItemResponse {
  id: UUID;
  name: string;
  status: ProjectStatus;
  kb_add_count: number;
  /** Name of the team that owns the project. */
  team_name: string;
  /** The paper's extracted title; null when unknown. */
  paper_title: string | null;
  /** ISO timestamp of when the project was created. */
  created_at: string;
  repo_url: string | null;
  /** Experiments the report marked reproduced; null (or absent) until there is a report. */
  reproduced_count?: number | null;
  /** Reproduced plus not-reproduced experiments in the report. */
  experiment_count?: number | null;
}

// GET /api/sessions/{session_id}
export interface AgentSessionResponse {
  session_id: UUID;
  project_id: UUID;
  team_id: UUID;
  started_by_user_id: UUID;
  started_at: string;
  agent_metadata: Record<string, unknown>;
}

// POST /api/teams/{team_id}/knowledge/papers
export interface KnowledgePaperAddRequest {
  source_ref?: string;
  public_project_id?: UUID;
  /** Optional; only with `source_ref`. */
  title?: string;
}
export interface KnowledgePaperAddResponse {
  node_id: UUID;
  paper_id: UUID;
  knowledge_base_id: UUID;
  edge_count: number;
  repo_url: string | null;
}

// POST /api/teams/{team_id}/knowledge/search
export interface KnowledgeSearchRequest {
  query: string;
  limit?: number;
}
export interface KnowledgeSearchResultResponse {
  node_id: UUID;
  paper_id: UUID;
  source_ref: string;
  title: string | null;
  score: number;
}

// GET /api/teams/{team_id}/knowledge
export type KnowledgeRelationship = "author" | "keyword" | "semantic";
export interface KnowledgeNodeResponse {
  node_id: UUID;
  paper_id: UUID;
  source_ref: string;
  title: string | null;
  project_id: UUID | null;
}
export interface KnowledgeEdgeResponse {
  id: UUID;
  source: UUID;
  target: UUID;
  relationship: KnowledgeRelationship;
  weight: number | null;
}
export interface KnowledgeGraphResponse {
  nodes: KnowledgeNodeResponse[];
  edges: KnowledgeEdgeResponse[];
}

// POST /api/internal/experiments
export interface ExperimentSubmissionRequest {
  project_id: UUID;
  experiment_id: UUID;
  variant?: RunVariant;
}
export interface ExperimentSubmissionResponse {
  project_id: UUID;
  experiment_id: UUID;
  variant: RunVariant;
  run_id: UUID;
}

// GET /api/health
export interface HealthResponse {
  status: string;
}

// GET /api/config
export interface ConfigResponse {
  submissions_enabled: boolean;
  submissions_disabled_reason: string | null;
}

// GET /api/me
export interface CurrentUserResponse {
  id: UUID;
  name: string;
  username: string;
}

// POST /api/users (sign-up)
export interface SignUpRequest {
  name: string;
  username: string;
  password: string;
}

// POST /api/sessions (login)
export interface LoginRequest {
  username: string;
  password: string;
}
export interface TokenResponse {
  access_token: string;
  token_type: string;
  user: CurrentUserResponse;
}

// GET /api/me/teams
export interface MembershipResponse {
  team_id: UUID;
  team_name: string;
  role: Role;
}

// GET /api/me/projects
export interface MyProjectResponse {
  id: UUID;
  name: string;
  status: string;
  team_id: UUID;
}

// PATCH /api/me
export interface UpdateProfileRequest {
  name: string;
}

// PUT /api/me/password
export interface ChangePasswordRequest {
  current_password: string;
  new_password: string;
}

// GET/PATCH /api/teams/{id}
export interface TeamDetailResponse {
  id: UUID;
  name: string;
  role: Role;
}
export interface TeamUpdateRequest {
  name: string;
}

// GET/POST /api/teams/{id}/members
export interface MemberResponse {
  user_id: UUID;
  name: string;
  username: string;
  role: Role;
}
export interface AddMemberRequest {
  username: string;
}

// PATCH /api/projects/{id}
export interface ProjectUpdateRequest {
  name?: string;
  visibility?: Visibility;
}
