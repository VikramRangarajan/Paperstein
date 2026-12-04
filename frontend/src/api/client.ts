/**
 * The single place the frontend talks to the backend `/api/*` surface.
 *
 * All requests go through {@link request}, which attaches the bearer token
 * (`Authorization: Bearer <token>`) when one is set, parses the JSON body, and
 * turns a non-OK response into an {@link ApiError} carrying the status and the
 * backend's `detail`. Views never call `fetch` directly, so error handling and
 * the auth contract live in one place.
 */

import type {
  AddMemberRequest,
  ChangePasswordRequest,
  ConfigResponse,
  CurrentUserResponse,
  FeedItemResponse,
  HealthResponse,
  KnowledgeGraphResponse,
  KnowledgePaperAddRequest,
  KnowledgePaperAddResponse,
  KnowledgeSearchResultResponse,
  LoginRequest,
  MemberResponse,
  MembershipResponse,
  MyProjectResponse,
  ProjectDetailResponse,
  ProjectSubmissionRequest,
  ProjectSubmissionResponse,
  ProjectSummaryResponse,
  ProjectUpdateRequest,
  SignUpRequest,
  TeamCreationRequest,
  TeamCreationResponse,
  TeamDetailResponse,
  TeamUpdateRequest,
  TokenResponse,
  TranscriptResponse,
  UpdateProfileRequest,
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

/** Status used on an {@link ApiError} when the request never got a response. */
export const NETWORK_ERROR_STATUS = 0;

let unauthorizedHandler: (() => void) | null = null;

/**
 * Register a hook called when an authenticated request (one that sent a token)
 * is answered with 401. The app uses it to sign out. Pass null to remove it.
 */
export function setUnauthorizedHandler(handler: (() => void) | null): void {
  unauthorizedHandler = handler;
}

/** Options for a single API call: the bearer token and request body. */
export interface RequestOptions {
  method?: string;
  token?: string | null;
  body?: unknown;
}

/**
 * Perform one API request and return the parsed JSON body typed as `T`.
 *
 * Attaches `Authorization: Bearer <token>` when `token` is a non-empty string,
 * sends `body` as JSON, and throws {@link ApiError} on a non-OK status. A `204`
 * (or any empty body) resolves to `undefined` cast to `T`.
 */
export async function request<T>(path: string, options: RequestOptions = {}): Promise<T> {
  const headers: Record<string, string> = {};
  if (options.body !== undefined) {
    headers["Content-Type"] = "application/json";
  }
  if (options.token) {
    headers.Authorization = `Bearer ${options.token}`;
  }

  let response: Response;
  let text: string;
  try {
    response = await fetch(`/api${path}`, {
      method: options.method ?? "GET",
      headers,
      body: options.body === undefined ? undefined : JSON.stringify(options.body),
    });
    text = await response.text();
  } catch {
    // Network failure: no HTTP status exists, so use 0 ("unreachable").
    throw new ApiError(NETWORK_ERROR_STATUS, "Network request failed");
  }

  let payload: unknown;
  if (text.length > 0) {
    try {
      payload = JSON.parse(text);
    } catch {
      // A non-JSON body (e.g. an HTML 502 page from a proxy): never show it.
      payload = undefined;
      if (response.ok) {
        throw new ApiError(502, "Unexpected response from the server");
      }
    }
  }

  if (!response.ok) {
    const detail =
      payload && typeof payload === "object" && "detail" in payload
        ? (payload as { detail: unknown }).detail
        : payload;
    if (response.status === 401 && options.token) {
      unauthorizedHandler?.();
    }
    throw new ApiError(response.status, detail);
  }

  return payload as T;
}

/** Typed wrappers, one per backend route, so views call a named method. */
export const api = {
  config(): Promise<ConfigResponse> {
    return request<ConfigResponse>("/config");
  },

  health(): Promise<HealthResponse> {
    return request<HealthResponse>("/health");
  },

  signUp(body: SignUpRequest): Promise<CurrentUserResponse> {
    return request<CurrentUserResponse>("/users", { method: "POST", body });
  },

  login(body: LoginRequest): Promise<TokenResponse> {
    return request<TokenResponse>("/sessions", { method: "POST", body });
  },

  me(token: string): Promise<CurrentUserResponse> {
    return request<CurrentUserResponse>("/me", { token });
  },

  updateProfile(token: string, body: UpdateProfileRequest): Promise<CurrentUserResponse> {
    return request<CurrentUserResponse>("/me", { method: "PATCH", token, body });
  },

  changePassword(token: string, body: ChangePasswordRequest): Promise<void> {
    return request<void>("/me/password", { method: "PUT", token, body });
  },

  deleteAccount(token: string): Promise<void> {
    return request<void>("/me", { method: "DELETE", token });
  },

  myTeams(token: string): Promise<MembershipResponse[]> {
    return request<MembershipResponse[]>("/me/teams", { token });
  },

  myProjects(token: string): Promise<MyProjectResponse[]> {
    return request<MyProjectResponse[]>("/me/projects", { token });
  },

  createTeam(token: string, body: TeamCreationRequest): Promise<TeamCreationResponse> {
    return request<TeamCreationResponse>("/teams", { method: "POST", token, body });
  },

  getTeam(token: string, teamId: string): Promise<TeamDetailResponse> {
    return request<TeamDetailResponse>(`/teams/${teamId}`, { token });
  },

  updateTeam(token: string, teamId: string, body: TeamUpdateRequest): Promise<TeamDetailResponse> {
    return request<TeamDetailResponse>(`/teams/${teamId}`, { method: "PATCH", token, body });
  },

  deleteTeam(token: string, teamId: string): Promise<void> {
    return request<void>(`/teams/${teamId}`, { method: "DELETE", token });
  },

  listMembers(token: string, teamId: string): Promise<MemberResponse[]> {
    return request<MemberResponse[]>(`/teams/${teamId}/members`, { token });
  },

  addMember(token: string, teamId: string, body: AddMemberRequest): Promise<MemberResponse> {
    return request<MemberResponse>(`/teams/${teamId}/members`, { method: "POST", token, body });
  },

  removeMember(token: string, teamId: string, userId: string): Promise<void> {
    return request<void>(`/teams/${teamId}/members/${userId}`, { method: "DELETE", token });
  },

  submitProject(
    token: string,
    teamId: UUID,
    body: ProjectSubmissionRequest,
  ): Promise<ProjectSubmissionResponse> {
    return request<ProjectSubmissionResponse>(`/teams/${teamId}/projects`, {
      method: "POST",
      token,
      body,
    });
  },

  listTeamProjects(token: string, teamId: UUID): Promise<ProjectSummaryResponse[]> {
    return request<ProjectSummaryResponse[]>(`/teams/${teamId}/projects`, { token });
  },

  getProject(token: string, projectId: string): Promise<ProjectDetailResponse> {
    return request<ProjectDetailResponse>(`/projects/${projectId}`, { token });
  },

  updateProject(
    token: string,
    projectId: string,
    body: ProjectUpdateRequest,
  ): Promise<ProjectSummaryResponse> {
    return request<ProjectSummaryResponse>(`/projects/${projectId}`, {
      method: "PATCH",
      token,
      body,
    });
  },

  deleteProject(token: string, projectId: string): Promise<void> {
    return request<void>(`/projects/${projectId}`, { method: "DELETE", token });
  },

  getTranscript(token: string, projectId: string): Promise<TranscriptResponse> {
    return request<TranscriptResponse>(`/projects/${projectId}/transcript`, { token });
  },

  addKnowledgePaper(
    token: string,
    teamId: UUID,
    body: KnowledgePaperAddRequest,
  ): Promise<KnowledgePaperAddResponse> {
    return request<KnowledgePaperAddResponse>(`/teams/${teamId}/knowledge/papers`, {
      method: "POST",
      token,
      body,
    });
  },

  getKnowledgeGraph(token: string, teamId: UUID): Promise<KnowledgeGraphResponse> {
    return request<KnowledgeGraphResponse>(`/teams/${teamId}/knowledge`, { token });
  },

  searchKnowledge(
    token: string,
    teamId: UUID,
    query: string,
  ): Promise<KnowledgeSearchResultResponse[]> {
    return request<KnowledgeSearchResultResponse[]>(`/teams/${teamId}/knowledge/search`, {
      method: "POST",
      token,
      body: { query },
    });
  },

  getFeed(token: string): Promise<FeedItemResponse[]> {
    return request<FeedItemResponse[]>("/feed", { token });
  },
};
