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
  test("GET attaches the auth header and prefixes /api, parsing JSON", async () => {
    const { calls } = stubFetch(200, { status: "ok" });
    const result = await request<{ status: string }>("/health", { authReference: "alice" });

    expect(result).toEqual({ status: "ok" });
    const [url, init] = calls[0];
    expect(url).toBe("/api/health");
    expect(init.method).toBe("GET");
    const headers = init.headers as Record<string, string>;
    expect(headers["X-Auth-Reference"]).toBe("alice");
    expect(headers["Content-Type"]).toBeUndefined();
  });

  test("omits the auth header when the reference is empty", async () => {
    const { calls } = stubFetch(200, { status: "ok" });
    await request("/health", { authReference: "" });
    const headers = calls[0][1].headers as Record<string, string>;
    expect(headers["X-Auth-Reference"]).toBeUndefined();
  });

  test("sends a JSON body with a Content-Type header", async () => {
    const { calls } = stubFetch(201, { id: "t1" });
    await request("/teams", { method: "POST", body: { name: "Lab" } });
    const [, init] = calls[0];
    expect(init.body).toBe('{"name":"Lab"}');
    expect((init.headers as Record<string, string>)["Content-Type"]).toBe("application/json");
  });

  test("passes through custom headers (agent token)", async () => {
    const { calls } = stubFetch(202, {});
    await request("/internal/experiments", {
      method: "POST",
      body: {},
      headers: { "X-Agent-Token": "tok" },
    });
    expect((calls[0][1].headers as Record<string, string>)["X-Agent-Token"]).toBe("tok");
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
  test("createTeam posts the body to /teams", async () => {
    const { calls } = stubFetch(201, { id: "t", name: "Lab", membership_id: "m" });
    const result = await api.createTeam("alice", { name: "Lab" });
    expect(result.id).toBe("t");
    expect(calls[0][0]).toBe("/api/teams");
    expect(calls[0][1].method).toBe("POST");
  });

  test("submitProject targets the team path", async () => {
    const { calls } = stubFetch(201, { id: "p", status: "submitted" });
    await api.submitProject("alice", "team-1", { source_ref: "x" });
    expect(calls[0][0]).toBe("/api/teams/team-1/projects");
  });

  test("listTeamProjects GETs the team projects path", async () => {
    const { calls } = stubFetch(200, []);
    await api.listTeamProjects("alice", "team-1");
    expect(calls[0][0]).toBe("/api/teams/team-1/projects");
    expect(calls[0][1].method).toBe("GET");
  });

  test("getProject targets the project path", async () => {
    const { calls } = stubFetch(200, { id: "p", status: "completed" });
    await api.getProject("alice", "proj-1");
    expect(calls[0][0]).toBe("/api/projects/proj-1");
  });

  test("getFeed targets the feed path", async () => {
    const { calls } = stubFetch(200, []);
    await api.getFeed("alice");
    expect(calls[0][0]).toBe("/api/feed");
  });

  test("getSession targets the session path", async () => {
    const { calls } = stubFetch(200, { session_id: "s" });
    await api.getSession("alice", "sess-1");
    expect(calls[0][0]).toBe("/api/sessions/sess-1");
  });

  test("addKnowledgePaper posts to the KB papers path", async () => {
    const { calls } = stubFetch(201, { node_id: "n" });
    await api.addKnowledgePaper("alice", "team-1", { source_ref: "x" });
    expect(calls[0][0]).toBe("/api/teams/team-1/knowledge/papers");
  });

  test("searchKnowledge posts to the KB search path", async () => {
    const { calls } = stubFetch(200, []);
    await api.searchKnowledge("alice", "team-1", { query: "attention" });
    expect(calls[0][0]).toBe("/api/teams/team-1/knowledge/search");
  });

  test("submitExperiment posts with the agent token header", async () => {
    const { calls } = stubFetch(202, { run_id: "r" });
    await api.submitExperiment("tok", {
      project_id: "p",
      experiment_id: "e",
      variant: "fixed",
    });
    expect(calls[0][0]).toBe("/api/internal/experiments");
    expect((calls[0][1].headers as Record<string, string>)["X-Agent-Token"]).toBe("tok");
  });

  test("health GETs the health path", async () => {
    const { calls } = stubFetch(200, { status: "ok" });
    const result = await api.health();
    expect(result.status).toBe("ok");
    expect(calls[0][0]).toBe("/api/health");
  });

  test("me GETs /me with the auth header", async () => {
    const { calls } = stubFetch(200, { id: "u", name: "Ada", auth_reference: "alice" });
    const result = await api.me("alice");
    expect(result.name).toBe("Ada");
    expect(calls[0][0]).toBe("/api/me");
    expect((calls[0][1].headers as Record<string, string>)["X-Auth-Reference"]).toBe("alice");
  });

  test("myTeams GETs /me/teams", async () => {
    const { calls } = stubFetch(200, []);
    await api.myTeams("alice");
    expect(calls[0][0]).toBe("/api/me/teams");
  });
});
