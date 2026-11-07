/**
 * The single place the frontend talks to the backend `/api/*` surface.
 *
 * All requests go through {@link request}, which attaches the demo auth header
 * (`X-Auth-Reference`) when a reference is set, parses the JSON body, and turns
 * a non-OK response into an {@link ApiError} carrying the status and the
 * backend's `detail`. Views never call `fetch` directly, so error handling and
 * the auth contract live in one place.
 */

import type {
  AgentSessionResponse,
  CurrentUserResponse,
  ExperimentSubmissionRequest,
  ExperimentSubmissionResponse,
  FeedItemResponse,
  HealthResponse,
  KnowledgePaperAddRequest,
  KnowledgePaperAddResponse,
  KnowledgeSearchRequest,
  KnowledgeSearchResultResponse,
  MembershipResponse,
  ProjectDetailResponse,
  ProjectSubmissionRequest,
  ProjectSubmissionResponse,
  ProjectSummaryResponse,
  TeamCreationRequest,
  TeamCreationResponse,
  UUID,
} from "./types.ts";

/** An error raised when the backend returns a non-2xx response. */
export class ApiError extends Error {
  readonly status: number;
  readonly detail: unknown;

  constructor(status: number, detail: unknown) {
    super(`Request failed with status ${status}: ${describeDetail(detail)}`);
    this.name = "ApiError";
    this.status = status;
    this.detail = detail;
  }
}

/**
 * Render a backend error `detail` as a human string.
 *
 * FastAPI returns `{detail: string}` for raised HTTPExceptions and
 * `{detail: [{loc, msg, type}, ...]}` for request-validation (422) errors; this
 * flattens both so a view can show a single line.
 */
export function describeDetail(detail: unknown): string {
  if (typeof detail === "string") {
    return detail;
  }
  if (Array.isArray(detail)) {
    return detail
      .map((item) => {
        if (item && typeof item === "object" && "msg" in item) {
          return String((item as { msg: unknown }).msg);
        }
        return JSON.stringify(item);
      })
      .join("; ");
  }
  return JSON.stringify(detail);
}

/** Options for a single API call: the auth reference and request body. */
export interface RequestOptions {
  method?: string;
  authReference?: string | null;
  body?: unknown;
  headers?: Record<string, string>;
}

/**
 * Perform one API request and return the parsed JSON body typed as `T`.
 *
 * Attaches `X-Auth-Reference` when `authReference` is a non-empty string, sends
 * `body` as JSON, and throws {@link ApiError} on a non-OK status. A `204` (or
 * any empty body) resolves to `undefined` cast to `T`.
 */
export async function request<T>(path: string, options: RequestOptions = {}): Promise<T> {
  const headers: Record<string, string> = { ...options.headers };
  if (options.body !== undefined) {
    headers["Content-Type"] = "application/json";
  }
  if (options.authReference) {
    headers["X-Auth-Reference"] = options.authReference;
  }

  const response = await fetch(`/api${path}`, {
    method: options.method ?? "GET",
    headers,
    body: options.body === undefined ? undefined : JSON.stringify(options.body),
  });

  const text = await response.text();
  const payload = text.length > 0 ? JSON.parse(text) : undefined;

  if (!response.ok) {
    const detail =
      payload && typeof payload === "object" && "detail" in payload
        ? (payload as { detail: unknown }).detail
        : payload;
    throw new ApiError(response.status, detail);
  }

  return payload as T;
}

/** Typed wrappers, one per backend route, so views call a named method. */
export const api = {
  health(): Promise<HealthResponse> {
    return request<HealthResponse>("/health");
  },

  me(authReference: string): Promise<CurrentUserResponse> {
    return request<CurrentUserResponse>("/me", { authReference });
  },

  myTeams(authReference: string): Promise<MembershipResponse[]> {
    return request<MembershipResponse[]>("/me/teams", { authReference });
  },

  createTeam(authReference: string, body: TeamCreationRequest): Promise<TeamCreationResponse> {
    return request<TeamCreationResponse>("/teams", {
      method: "POST",
      authReference,
      body,
    });
  },

  submitProject(
    authReference: string,
    teamId: UUID,
    body: ProjectSubmissionRequest,
  ): Promise<ProjectSubmissionResponse> {
    return request<ProjectSubmissionResponse>(`/teams/${teamId}/projects`, {
      method: "POST",
      authReference,
      body,
    });
  },

  listTeamProjects(authReference: string, teamId: UUID): Promise<ProjectSummaryResponse[]> {
    return request<ProjectSummaryResponse[]>(`/teams/${teamId}/projects`, {
      authReference,
    });
  },

  getProject(authReference: string, projectId: string): Promise<ProjectDetailResponse> {
    return request<ProjectDetailResponse>(`/projects/${projectId}`, {
      authReference,
    });
  },

  getFeed(authReference: string): Promise<FeedItemResponse[]> {
    return request<FeedItemResponse[]>("/feed", { authReference });
  },

  getSession(authReference: string, sessionId: string): Promise<AgentSessionResponse> {
    return request<AgentSessionResponse>(`/sessions/${sessionId}`, {
      authReference,
    });
  },

  addKnowledgePaper(
    authReference: string,
    teamId: UUID,
    body: KnowledgePaperAddRequest,
  ): Promise<KnowledgePaperAddResponse> {
    return request<KnowledgePaperAddResponse>(`/teams/${teamId}/knowledge/papers`, {
      method: "POST",
      authReference,
      body,
    });
  },

  searchKnowledge(
    authReference: string,
    teamId: UUID,
    body: KnowledgeSearchRequest,
  ): Promise<KnowledgeSearchResultResponse[]> {
    return request<KnowledgeSearchResultResponse[]>(`/teams/${teamId}/knowledge/search`, {
      method: "POST",
      authReference,
      body,
    });
  },

  submitExperiment(
    agentToken: string,
    body: ExperimentSubmissionRequest,
  ): Promise<ExperimentSubmissionResponse> {
    return request<ExperimentSubmissionResponse>("/internal/experiments", {
      method: "POST",
      body,
      headers: { "X-Agent-Token": agentToken },
    });
  },
};
