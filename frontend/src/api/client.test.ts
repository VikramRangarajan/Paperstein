import { afterEach, describe, expect, mock, test } from "bun:test";
import { ApiError, api, describeDetail, request, setUnauthorizedHandler } from "./client.ts";

/** Install a fake `fetch` that records its call and returns a canned response. */
function stubFetch(status: number, body: unknown): { calls: Array<[string, RequestInit]> } {
  const calls: Array<[string, RequestInit]> = [];
  const text = body === undefined ? "" : JSON.stringify(body);
  globalThis.fetch = mock((url: string, init: RequestInit) => {
    calls.push([url, init]);
    return Promise.resolve(
      new Response(text, { status, headers: { "Content-Type": "application/json" } }),
    );
  }) as unknown as typeof fetch;
  return { calls };
}

afterEach(() => {
  mock.restore();
});

describe("describeDetail", () => {
  test("returns a string detail unchanged", () => {
    expect(describeDetail("Not found")).toBe("Not found");
  });

  test("flattens a FastAPI validation-error array by msg", () => {
    const detail = [
      { loc: ["body", "name"], msg: "field required", type: "missing" },
      { loc: ["body", "x"], msg: "too short", type: "value_error" },
    ];
    expect(describeDetail(detail)).toBe("field required; too short");
  });

  test("stringifies array items without a msg", () => {
    expect(describeDetail([{ code: 1 }])).toBe('{"code":1}');
  });

  test("stringifies a non-string, non-array detail", () => {
    expect(describeDetail({ a: 1 })).toBe('{"a":1}');
  });
});

describe("ApiError", () => {
  test("carries the status and detail and a readable message", () => {
    const error = new ApiError(404, "Project not found");
    expect(error.status).toBe(404);
    expect(error.detail).toBe("Project not found");
    expect(error.message).toContain("404");
    expect(error.message).toContain("Project not found");
    expect(error.name).toBe("ApiError");
  });
});

describe("request", () => {
  test("GET attaches the bearer token and prefixes /api, parsing JSON", async () => {
    const { calls } = stubFetch(200, { status: "ok" });
    const result = await request<{ status: string }>("/health", { token: "jwt-abc" });

    expect(result).toEqual({ status: "ok" });
    const [url, init] = calls[0];
    expect(url).toBe("/api/health");
    expect(init.method).toBe("GET");
    const headers = init.headers as Record<string, string>;
    expect(headers.Authorization).toBe("Bearer jwt-abc");
    expect(headers["Content-Type"]).toBeUndefined();
  });

  test("omits the Authorization header when no token is given", async () => {
    const { calls } = stubFetch(200, { status: "ok" });
    await request("/health", { token: "" });
    const headers = calls[0][1].headers as Record<string, string>;
    expect(headers.Authorization).toBeUndefined();
  });

  test("sends a JSON body with a Content-Type header", async () => {
    const { calls } = stubFetch(201, { id: "t1" });
    await request("/teams", { method: "POST", body: { name: "Lab" } });
    const [, init] = calls[0];
    expect(init.body).toBe('{"name":"Lab"}');
    expect((init.headers as Record<string, string>)["Content-Type"]).toBe("application/json");
  });

  test("resolves to undefined on an empty body", async () => {
    stubFetch(204, undefined);
    const result = await request("/health");
    expect(result).toBeUndefined();
  });

  test("throws ApiError carrying the backend detail on a non-OK response", async () => {
    stubFetch(403, { detail: "Not a member of this team" });
    expect(request("/teams/x/projects")).rejects.toMatchObject({
      status: 403,
      detail: "Not a member of this team",
    });
  });

  test("throws ApiError with the whole payload when there is no detail key", async () => {
    stubFetch(500, { oops: true });
    try {
      await request("/health");
      throw new Error("expected throw");
    } catch (error) {
      expect(error).toBeInstanceOf(ApiError);
      expect((error as ApiError).detail).toEqual({ oops: true });
    }
  });
});

describe("request resilience", () => {
  afterEach(() => setUnauthorizedHandler(null));

  function stubText(status: number, text: string) {
    globalThis.fetch = mock(() =>
      Promise.resolve(new Response(text, { status })),
    ) as unknown as typeof fetch;
  }

  test("a network failure becomes an ApiError with status 0", async () => {
    globalThis.fetch = mock(() => Promise.reject(new TypeError("Failed to fetch"))) as never;
    expect(request("/health")).rejects.toMatchObject({ status: 0 });
  });

  test("a non-JSON error body yields an ApiError without a parse error", async () => {
    stubText(502, "<html>Bad Gateway</html>");
    expect(request("/health")).rejects.toMatchObject({ status: 502, detail: undefined });
  });

  test("a non-JSON success body is reported as a 502", async () => {
    stubText(200, "<html>oops</html>");
    expect(request("/health")).rejects.toMatchObject({ status: 502 });
  });

  test("401 on an authenticated request calls the unauthorized handler", async () => {
    let calls = 0;
    setUnauthorizedHandler(() => {
      calls += 1;
    });
    stubFetch(401, { detail: "Not authenticated" });
    await request("/me", { token: "jwt" }).catch(() => undefined);
    expect(calls).toBe(1);
  });

  test("401 without a token (bad login) does not call the handler", async () => {
    let calls = 0;
    setUnauthorizedHandler(() => {
      calls += 1;
    });
    stubFetch(401, { detail: "Invalid credentials" });
    await request("/sessions", { method: "POST", body: {} }).catch(() => undefined);
    expect(calls).toBe(0);
  });

  test("401 with a token still throws when no handler is set", async () => {
    stubFetch(401, { detail: "x" });
    expect(request("/me", { token: "jwt" })).rejects.toMatchObject({ status: 401 });
  });
});

describe("api wrappers", () => {
  test("signUp posts to /users", async () => {
    const { calls } = stubFetch(201, { id: "u", name: "Ada", username: "ada" });
    await api.signUp({ name: "Ada", username: "ada", password: "s3cretpw!" });
    expect(calls[0][0]).toBe("/api/users");
    expect(calls[0][1].method).toBe("POST");
  });

  test("login posts to /sessions and returns a token", async () => {
    const { calls } = stubFetch(200, { access_token: "jwt", token_type: "bearer", user: {} });
    const result = await api.login({ username: "ada", password: "pw" });
    expect(result.access_token).toBe("jwt");
    expect(calls[0][0]).toBe("/api/sessions");
  });

  test("me GETs /me with the token", async () => {
    const { calls } = stubFetch(200, { id: "u", name: "Ada", username: "ada" });
    await api.me("jwt");
    expect(calls[0][0]).toBe("/api/me");
    expect((calls[0][1].headers as Record<string, string>).Authorization).toBe("Bearer jwt");
  });

  test("myTeams GETs /me/teams", async () => {
    const { calls } = stubFetch(200, []);
    await api.myTeams("jwt");
    expect(calls[0][0]).toBe("/api/me/teams");
  });

  test("createTeam posts the body to /teams", async () => {
    const { calls } = stubFetch(201, { id: "t", name: "Lab", membership_id: "m" });
    const result = await api.createTeam("jwt", { name: "Lab" });
    expect(result.id).toBe("t");
    expect(calls[0][0]).toBe("/api/teams");
  });

  test("submitProject targets the team path with a named project", async () => {
    const { calls } = stubFetch(201, { id: "p", status: "submitted" });
    await api.submitProject("jwt", "team-1", { name: "P", source_ref: "x" });
    expect(calls[0][0]).toBe("/api/teams/team-1/projects");
    expect(JSON.parse(calls[0][1].body as string)).toEqual({ name: "P", source_ref: "x" });
  });

  test("listTeamProjects GETs the team projects path", async () => {
    const { calls } = stubFetch(200, []);
    await api.listTeamProjects("jwt", "team-1");
    expect(calls[0][0]).toBe("/api/teams/team-1/projects");
  });

  test("getProject targets the project path", async () => {
    const { calls } = stubFetch(200, { id: "p", name: "P", status: "completed" });
    await api.getProject("jwt", "proj-1");
    expect(calls[0][0]).toBe("/api/projects/proj-1");
  });

  test("getFeed targets the feed path", async () => {
    const { calls } = stubFetch(200, []);
    await api.getFeed("jwt");
    expect(calls[0][0]).toBe("/api/feed");
  });

  test("updateProfile PATCHes /me", async () => {
    const { calls } = stubFetch(200, { id: "u", name: "New", username: "ada" });
    await api.updateProfile("jwt", { name: "New" });
    expect(calls[0][0]).toBe("/api/me");
    expect(calls[0][1].method).toBe("PATCH");
  });

  test("changePassword PUTs /me/password", async () => {
    const { calls } = stubFetch(204, undefined);
    await api.changePassword("jwt", { current_password: "a", new_password: "bbbbbbbb" });
    expect(calls[0][0]).toBe("/api/me/password");
    expect(calls[0][1].method).toBe("PUT");
  });

  test("deleteAccount DELETEs /me", async () => {
    const { calls } = stubFetch(204, undefined);
    await api.deleteAccount("jwt");
    expect(calls[0][0]).toBe("/api/me");
    expect(calls[0][1].method).toBe("DELETE");
  });

  test("myProjects GETs /me/projects", async () => {
    const { calls } = stubFetch(200, []);
    await api.myProjects("jwt");
    expect(calls[0][0]).toBe("/api/me/projects");
  });

  test("getTeam / updateTeam / deleteTeam target the team path", async () => {
    stubFetch(200, { id: "t", name: "T", role: "leader" });
    await api.getTeam("jwt", "team-1");
    const upd = stubFetch(200, { id: "t", name: "T2", role: "leader" });
    await api.updateTeam("jwt", "team-1", { name: "T2" });
    expect(upd.calls[0][0]).toBe("/api/teams/team-1");
    expect(upd.calls[0][1].method).toBe("PATCH");
    const del = stubFetch(204, undefined);
    await api.deleteTeam("jwt", "team-1");
    expect(del.calls[0][1].method).toBe("DELETE");
  });

  test("listMembers / addMember / removeMember target the members path", async () => {
    const list = stubFetch(200, []);
    await api.listMembers("jwt", "team-1");
    expect(list.calls[0][0]).toBe("/api/teams/team-1/members");
    const add = stubFetch(201, { user_id: "u", name: "B", username: "bob", role: "member" });
    await api.addMember("jwt", "team-1", { username: "bob" });
    expect(add.calls[0][1].method).toBe("POST");
    const rm = stubFetch(204, undefined);
    await api.removeMember("jwt", "team-1", "user-9");
    expect(rm.calls[0][0]).toBe("/api/teams/team-1/members/user-9");
    expect(rm.calls[0][1].method).toBe("DELETE");
  });

  test("updateProject / deleteProject target the project path", async () => {
    const upd = stubFetch(200, { id: "p", name: "N", status: "submitted" });
    await api.updateProject("jwt", "proj-1", { name: "N" });
    expect(upd.calls[0][0]).toBe("/api/projects/proj-1");
    expect(upd.calls[0][1].method).toBe("PATCH");
    const del = stubFetch(204, undefined);
    await api.deleteProject("jwt", "proj-1");
    expect(del.calls[0][1].method).toBe("DELETE");
  });

  test("health GETs the health path", async () => {
    const { calls } = stubFetch(200, { status: "ok" });
    const result = await api.health();
    expect(result.status).toBe("ok");
    expect(calls[0][0]).toBe("/api/health");
  });

  test("getTranscript GETs the transcript path", async () => {
    const { calls } = stubFetch(200, { path: "t", content: "c", truncated: false });
    const result = await api.getTranscript("jwt", "proj-1");
    expect(result.content).toBe("c");
    expect(calls[0][0]).toBe("/api/projects/proj-1/transcript");
  });

  test("addKnowledgePaper / searchKnowledge POST to the team knowledge paths", async () => {
    const add = stubFetch(201, { node_id: "n" });
    await api.addKnowledgePaper("jwt", "t1", { source_ref: "arXiv:1" });
    expect(add.calls[0][0]).toBe("/api/teams/t1/knowledge/papers");
    expect(add.calls[0][1].method).toBe("POST");
    const search = stubFetch(200, []);
    await api.searchKnowledge("jwt", "t1", "q");
    expect(search.calls[0][0]).toBe("/api/teams/t1/knowledge/search");
    expect(JSON.parse(search.calls[0][1].body as string)).toEqual({ query: "q" });
    const graph = stubFetch(200, { nodes: [], edges: [] });
    await api.getKnowledgeGraph("jwt", "t1");
    expect(graph.calls[0][0]).toBe("/api/teams/t1/knowledge");
  });
});
