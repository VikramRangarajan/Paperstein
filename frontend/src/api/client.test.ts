import { afterEach, describe, expect, mock, test } from "bun:test";
import { ApiError, api, describeDetail, request } from "./client.ts";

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

  test("getSession targets the session path", async () => {
    const { calls } = stubFetch(200, { session_id: "s" });
    await api.getSession("jwt", "sess-1");
    expect(calls[0][0]).toBe("/api/sessions/sess-1");
  });

  test("health GETs the health path", async () => {
    const { calls } = stubFetch(200, { status: "ok" });
    const result = await api.health();
    expect(result.status).toBe("ok");
    expect(calls[0][0]).toBe("/api/health");
  });
});
