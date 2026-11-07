import { afterEach, describe, expect, mock, test } from "bun:test";
import type { CurrentUserResponse } from "../api/types.ts";
import { buildConsole } from "./console.ts";
import { SessionStore } from "./session.ts";

class FakeStorage implements Storage {
  private readonly map = new Map<string, string>();
  get length(): number {
    return this.map.size;
  }
  clear(): void {
    this.map.clear();
  }
  getItem(key: string): string | null {
    return this.map.get(key) ?? null;
  }
  key(index: number): string | null {
    return [...this.map.keys()][index] ?? null;
  }
  removeItem(key: string): void {
    this.map.delete(key);
  }
  setItem(key: string, value: string): void {
    this.map.set(key, value);
  }
}

const USER: CurrentUserResponse = { id: "u", name: "Alice Chen", auth_reference: "alice" };

type Route = (init: RequestInit) => { status: number; body: unknown };

/**
 * Route stubbed fetch calls by method+path. Each handler returns a canned
 * status+body; unmatched routes 404 so a missing stub is obvious.
 */
function stubRoutes(routes: Record<string, Route>): { calls: Array<[string, RequestInit]> } {
  const calls: Array<[string, RequestInit]> = [];
  globalThis.fetch = mock((url: string, init: RequestInit) => {
    calls.push([url, init]);
    const key = `${init.method ?? "GET"} ${url}`;
    const handler = routes[key];
    const { status, body } = handler
      ? handler(init)
      : { status: 404, body: { detail: `no stub for ${key}` } };
    return Promise.resolve(
      new Response(JSON.stringify(body), {
        status,
        headers: { "Content-Type": "application/json" },
      }),
    );
  }) as unknown as typeof fetch;
  return { calls };
}

function signedInStore(): SessionStore {
  const store = new SessionStore(new FakeStorage());
  store.signIn("alice", USER);
  return store;
}

/** Wait a couple of macrotasks for async dropdown/panel renders to settle. */
async function settle(): Promise<void> {
  await new Promise((resolve) => setTimeout(resolve, 0));
  await new Promise((resolve) => setTimeout(resolve, 0));
}

function sectionByTitle(root: HTMLElement, title: string): HTMLElement {
  const section = [...root.querySelectorAll("section.panel")].find(
    (s) => s.querySelector("h2")?.textContent === title,
  );
  if (!section) {
    throw new Error(`section not found: ${title}`);
  }
  return section as HTMLElement;
}

afterEach(() => {
  mock.restore();
});

describe("buildConsole header", () => {
  test("shows the signed-in user and logs out", async () => {
    stubRoutes({ "GET /api/me/teams": () => ({ status: 200, body: [] }) });
    const store = signedInStore();
    const root = buildConsole(store, USER);
    await settle();

    expect(root.querySelector(".current")?.textContent).toContain("Alice Chen");
    root.querySelector("header button")?.dispatchEvent(new Event("click"));
    expect(store.isSignedIn).toBe(false);
  });
});

describe("team section", () => {
  test("populates the teams dropdown from /me/teams", async () => {
    stubRoutes({
      "GET /api/me/teams": () => ({
        status: 200,
        body: [
          { team_id: "t-nlp", team_name: "NLP Group", role: "member" },
          { team_id: "t-vis", team_name: "Vision Lab", role: "leader" },
        ],
      }),
    });
    const root = buildConsole(signedInStore(), USER);
    await settle();

    const team = sectionByTitle(root, "Team");
    const options = [...team.querySelectorAll("select option")];
    // placeholder + two teams
    expect(options.map((o) => (o as HTMLOptionElement).value)).toEqual(["", "t-nlp", "t-vis"]);
    expect(options[1].textContent).toBe("NLP Group — member");
  });

  test("shows a hint when the user is in no teams", async () => {
    stubRoutes({ "GET /api/me/teams": () => ({ status: 200, body: [] }) });
    const root = buildConsole(signedInStore(), USER);
    await settle();

    expect(sectionByTitle(root, "Team").querySelector(".status")?.textContent).toContain(
      "no teams yet",
    );
  });

  test("shows an error when teams fail to load", async () => {
    stubRoutes({ "GET /api/me/teams": () => ({ status: 500, body: { detail: "boom" } }) });
    const root = buildConsole(signedInStore(), USER);
    await settle();

    expect(sectionByTitle(root, "Team").querySelector(".error")).not.toBeNull();
  });

  test("creating a team reloads the dropdown and selects the new team", async () => {
    let teamsCall = 0;
    stubRoutes({
      "GET /api/me/teams": () => {
        teamsCall += 1;
        const body =
          teamsCall === 1 ? [] : [{ team_id: "t-new", team_name: "My Lab", role: "leader" }];
        return { status: 200, body };
      },
      "POST /api/teams": () => ({
        status: 201,
        body: { id: "t-new", name: "My Lab", membership_id: "m1" },
      }),
      "GET /api/teams/t-new/projects": () => ({ status: 200, body: [] }),
    });
    const root = buildConsole(signedInStore(), USER);
    await settle();

    const team = sectionByTitle(root, "Team");
    (team.querySelector('input[type="text"]') as HTMLInputElement).value = "My Lab";
    [...team.querySelectorAll("button")]
      .find((b) => b.textContent === "Create team")
      ?.dispatchEvent(new Event("click"));
    await settle();

    const dropdown = team.querySelector("select") as HTMLSelectElement;
    expect(dropdown.value).toBe("t-new");
    expect(team.querySelector(".output pre.json")?.textContent).toContain("My Lab");
  });
});

describe("projects section", () => {
  test("hints to pick a team before a project dropdown exists", async () => {
    stubRoutes({ "GET /api/me/teams": () => ({ status: 200, body: [] }) });
    const root = buildConsole(signedInStore(), USER);
    await settle();

    expect(sectionByTitle(root, "Projects").querySelector(".status")?.textContent).toContain(
      "Pick a team",
    );
  });

  test("loads the team's projects once a team is selected", async () => {
    stubRoutes({
      "GET /api/me/teams": () => ({
        status: 200,
        body: [{ team_id: "t-vis", team_name: "Vision Lab", role: "leader" }],
      }),
      "GET /api/teams/t-vis/projects": () => ({
        status: 200,
        body: [{ id: "p1", status: "completed" }],
      }),
    });
    const root = buildConsole(signedInStore(), USER);
    await settle();

    // Select the team (auto-selected is not done, so pick it explicitly).
    const teamSelect = sectionByTitle(root, "Team").querySelector("select") as HTMLSelectElement;
    teamSelect.value = "t-vis";
    teamSelect.dispatchEvent(new Event("change"));
    await settle();

    const projects = sectionByTitle(root, "Projects");
    const options = [...projects.querySelectorAll("select option")];
    expect(options.map((o) => (o as HTMLOptionElement).value)).toEqual(["", "p1"]);
    expect(options[1].textContent).toContain("completed");
  });

  test("submitting a project errors when no team is selected", async () => {
    stubRoutes({ "GET /api/me/teams": () => ({ status: 200, body: [] }) });
    const root = buildConsole(signedInStore(), USER);
    await settle();

    const projects = sectionByTitle(root, "Projects");
    [...projects.querySelectorAll("button")]
      .find((b) => b.textContent === "Submit project")
      ?.dispatchEvent(new Event("click"));
    await settle();

    expect(projects.querySelector(".output .error")?.textContent).toContain("Pick a team");
  });

  test("submitting a project posts to the selected team and reloads projects", async () => {
    const { calls } = stubRoutes({
      "GET /api/me/teams": () => ({
        status: 200,
        body: [{ team_id: "t-vis", team_name: "Vision Lab", role: "leader" }],
      }),
      "GET /api/teams/t-vis/projects": () => ({ status: 200, body: [] }),
      "POST /api/teams/t-vis/projects": () => ({
        status: 201,
        body: { id: "p-new", status: "submitted" },
      }),
    });
    const root = buildConsole(signedInStore(), USER);
    await settle();

    const teamSelect = sectionByTitle(root, "Team").querySelector("select") as HTMLSelectElement;
    teamSelect.value = "t-vis";
    teamSelect.dispatchEvent(new Event("change"));
    await settle();

    const projects = sectionByTitle(root, "Projects");
    (projects.querySelector('input[type="text"]') as HTMLInputElement).value = "a ref";
    [...projects.querySelectorAll("button")]
      .find((b) => b.textContent === "Submit project")
      ?.dispatchEvent(new Event("click"));
    await settle();

    expect(calls.some(([url]) => url === "/api/teams/t-vis/projects")).toBe(true);
    expect(projects.querySelector(".output pre.json")?.textContent).toContain("submitted");
  });

  test("submitting a project auto-selects it when it appears in the reloaded list", async () => {
    let projectsCall = 0;
    stubRoutes({
      "GET /api/me/teams": () => ({
        status: 200,
        body: [{ team_id: "t-vis", team_name: "Vision Lab", role: "leader" }],
      }),
      "GET /api/teams/t-vis/projects": () => {
        projectsCall += 1;
        const body = projectsCall <= 1 ? [] : [{ id: "p-new", status: "submitted" }];
        return { status: 200, body };
      },
      "POST /api/teams/t-vis/projects": () => ({
        status: 201,
        body: { id: "p-new", status: "submitted" },
      }),
    });
    const root = buildConsole(signedInStore(), USER);
    await settle();

    const teamSelect = sectionByTitle(root, "Team").querySelector("select") as HTMLSelectElement;
    teamSelect.value = "t-vis";
    teamSelect.dispatchEvent(new Event("change"));
    await settle();

    const projects = sectionByTitle(root, "Projects");
    (projects.querySelector('input[type="text"]') as HTMLInputElement).value = "a ref";
    [...projects.querySelectorAll("button")]
      .find((b) => b.textContent === "Submit project")
      ?.dispatchEvent(new Event("click"));
    await settle();

    // The reloaded dropdown contains the new project and is auto-selected.
    const projectSelect = projects.querySelector("select") as HTMLSelectElement;
    expect(projectSelect.value).toBe("p-new");
  });

  test("get project errors when no project is selected", async () => {
    stubRoutes({
      "GET /api/me/teams": () => ({
        status: 200,
        body: [{ team_id: "t-vis", team_name: "Vision Lab", role: "leader" }],
      }),
      "GET /api/teams/t-vis/projects": () => ({ status: 200, body: [] }),
    });
    const root = buildConsole(signedInStore(), USER);
    await settle();

    const projects = sectionByTitle(root, "Projects");
    [...projects.querySelectorAll("button")]
      .find((b) => b.textContent === "Get project")
      ?.dispatchEvent(new Event("click"));
    await settle();

    expect(projects.querySelector(".output .error")?.textContent).toContain("Pick a project");
  });

  test("get project fetches the selected project", async () => {
    const { calls } = stubRoutes({
      "GET /api/me/teams": () => ({
        status: 200,
        body: [{ team_id: "t-vis", team_name: "Vision Lab", role: "leader" }],
      }),
      "GET /api/teams/t-vis/projects": () => ({
        status: 200,
        body: [{ id: "p1", status: "completed" }],
      }),
      "GET /api/projects/p1": () => ({
        status: 200,
        body: { id: "p1", status: "completed", report: null },
      }),
    });
    const root = buildConsole(signedInStore(), USER);
    await settle();

    const teamSelect = sectionByTitle(root, "Team").querySelector("select") as HTMLSelectElement;
    teamSelect.value = "t-vis";
    teamSelect.dispatchEvent(new Event("change"));
    await settle();

    const projects = sectionByTitle(root, "Projects");
    const projectSelect = projects.querySelector("select") as HTMLSelectElement;
    projectSelect.value = "p1";
    projectSelect.dispatchEvent(new Event("change"));
    [...projects.querySelectorAll("button")]
      .find((b) => b.textContent === "Get project")
      ?.dispatchEvent(new Event("click"));
    await settle();

    expect(calls.some(([url]) => url === "/api/projects/p1")).toBe(true);
    expect(projects.querySelector(".output pre.json")?.textContent).toContain("completed");
  });

  test("shows an error when the team's projects fail to load", async () => {
    stubRoutes({
      "GET /api/me/teams": () => ({
        status: 200,
        body: [{ team_id: "t-vis", team_name: "Vision Lab", role: "leader" }],
      }),
      "GET /api/teams/t-vis/projects": () => ({ status: 500, body: { detail: "nope" } }),
    });
    const root = buildConsole(signedInStore(), USER);
    await settle();

    const teamSelect = sectionByTitle(root, "Team").querySelector("select") as HTMLSelectElement;
    teamSelect.value = "t-vis";
    teamSelect.dispatchEvent(new Event("change"));
    await settle();

    expect(sectionByTitle(root, "Projects").querySelector(".error")).not.toBeNull();
  });
});

describe("standalone panels", () => {
  test("health, feed, and session panels issue their requests", async () => {
    const { calls } = stubRoutes({
      "GET /api/me/teams": () => ({ status: 200, body: [] }),
      "GET /api/health": () => ({ status: 200, body: { status: "ok" } }),
      "GET /api/feed": () => ({ status: 200, body: [] }),
      "GET /api/sessions/s1": () => ({ status: 200, body: { session_id: "s1" } }),
    });
    const root = buildConsole(signedInStore(), USER);
    await settle();

    sectionByTitle(root, "Health").querySelector("button")?.dispatchEvent(new Event("click"));
    sectionByTitle(root, "Public feed").querySelector("button")?.dispatchEvent(new Event("click"));
    const sessionPanel = sectionByTitle(root, "Get agent session");
    (sessionPanel.querySelector('input[type="text"]') as HTMLInputElement).value = "s1";
    sessionPanel.querySelector("button")?.dispatchEvent(new Event("click"));
    await settle();

    expect(calls.some(([url]) => url === "/api/health")).toBe(true);
    expect(calls.some(([url]) => url === "/api/feed")).toBe(true);
    expect(calls.some(([url]) => url === "/api/sessions/s1")).toBe(true);
  });
});
