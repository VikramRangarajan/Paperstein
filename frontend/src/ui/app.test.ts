import { afterEach, describe, expect, mock, test } from "bun:test";
import { buildApp, buildIdentityBar, mountApp } from "./app.ts";
import { SessionStore } from "./session.ts";

/** In-memory Storage so SessionStore never touches real localStorage. */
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

/** Record every fetch call and reply with a canned OK JSON body. */
function stubFetch(body: unknown = { ok: true }): { calls: Array<[string, RequestInit]> } {
  const calls: Array<[string, RequestInit]> = [];
  globalThis.fetch = mock((url: string, init: RequestInit) => {
    calls.push([url, init]);
    return Promise.resolve(
      new Response(JSON.stringify(body), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      }),
    );
  }) as unknown as typeof fetch;
  return { calls };
}

function newStore(reference = ""): SessionStore {
  const store = new SessionStore(new FakeStorage());
  if (reference) {
    store.setAuthReference(reference);
  }
  return store;
}

/** Find a panel section by its <h2> title. */
function panelByTitle(root: HTMLElement, title: string): HTMLElement {
  const panel = [...root.querySelectorAll("section.panel")].find(
    (section) => section.querySelector("h2")?.textContent === title,
  );
  if (!panel) {
    throw new Error(`panel not found: ${title}`);
  }
  return panel as HTMLElement;
}

/** Click a panel's button and wait for its async output to render. */
async function runPanel(root: HTMLElement, title: string): Promise<HTMLElement> {
  const panel = panelByTitle(root, title);
  const button = panel.querySelector("button");
  button?.dispatchEvent(new Event("click"));
  // Two macrotask turns: one for fetch, one for the output render.
  await new Promise((resolve) => setTimeout(resolve, 0));
  await new Promise((resolve) => setTimeout(resolve, 0));
  return panel.querySelector(".output") as HTMLElement;
}

/** Set a panel field (matched by its label text) to a value. */
function setField(root: HTMLElement, title: string, label: string, value: string): void {
  const panel = panelByTitle(root, title);
  const row = [...panel.querySelectorAll("label.field")].find(
    (labelEl) => labelEl.querySelector("span")?.textContent === label,
  );
  const input = row?.querySelector("input");
  if (!input) {
    throw new Error(`field not found: ${title} / ${label}`);
  }
  input.value = value;
}

afterEach(() => {
  mock.restore();
});

describe("buildIdentityBar", () => {
  test("shows 'Not signed in' with an empty store", () => {
    const bar = buildIdentityBar(newStore());
    expect(bar.querySelector(".current")?.textContent).toBe("Not signed in");
  });

  test("shows the active reference and updates it on Set", () => {
    const store = newStore("alice");
    const bar = buildIdentityBar(store);
    expect(bar.querySelector(".current")?.textContent).toBe("Signed in as: alice");

    const input = bar.querySelector("input") as HTMLInputElement;
    input.value = "  bob  ";
    bar.querySelector("button")?.dispatchEvent(new Event("click"));

    expect(store.authReference).toBe("bob");
    expect(bar.querySelector(".current")?.textContent).toBe("Signed in as: bob");
  });
});

describe("buildApp panels", () => {
  test("health runs without auth and shows the result", async () => {
    const { calls } = stubFetch({ status: "ok" });
    const root = buildApp(newStore());
    const output = await runPanel(root, "Health");
    expect(output.querySelector("pre.json")?.textContent).toContain('"status": "ok"');
    expect(calls[0][0]).toBe("/api/health");
  });

  test("auth-guarded panels error when no reference is set", async () => {
    stubFetch();
    const root = buildApp(newStore());
    const output = await runPanel(root, "Home feed");
    expect(output.querySelector(".error")?.textContent).toContain("Set an auth reference");
  });

  test("feed loads with an auth reference", async () => {
    const { calls } = stubFetch([]);
    const root = buildApp(newStore("alice"));
    await runPanel(root, "Home feed");
    expect(calls[0][0]).toBe("/api/feed");
    expect((calls[0][1].headers as Record<string, string>)["X-Auth-Reference"]).toBe("alice");
  });

  test("create team posts the typed name", async () => {
    const { calls } = stubFetch({ id: "t" });
    const root = buildApp(newStore("alice"));
    setField(root, "Create team", "Team name", "Vision Lab");
    await runPanel(root, "Create team");
    expect(calls[0][0]).toBe("/api/teams");
    expect(calls[0][1].body).toBe('{"name":"Vision Lab"}');
  });

  test("submit project sends optional source ref and repo url", async () => {
    const { calls } = stubFetch({ id: "p", status: "submitted" });
    const root = buildApp(newStore("alice"));
    setField(root, "Submit project", "Team id", "team-1");
    setField(root, "Submit project", "Source ref", "paper-ref");
    setField(root, "Submit project", "Repository URL", "");
    await runPanel(root, "Submit project");
    expect(calls[0][0]).toBe("/api/teams/team-1/projects");
    expect(JSON.parse(calls[0][1].body as string)).toEqual({ source_ref: "paper-ref" });
  });

  test("list team projects targets the team path", async () => {
    const { calls } = stubFetch([]);
    const root = buildApp(newStore("alice"));
    setField(root, "List team projects", "Team id", "team-9");
    await runPanel(root, "List team projects");
    expect(calls[0][0]).toBe("/api/teams/team-9/projects");
  });

  test("get project targets the project path", async () => {
    const { calls } = stubFetch({ id: "p", status: "completed" });
    const root = buildApp(newStore("alice"));
    setField(root, "Get project", "Project id", "proj-7");
    await runPanel(root, "Get project");
    expect(calls[0][0]).toBe("/api/projects/proj-7");
  });

  test("get session targets the session path", async () => {
    const { calls } = stubFetch({ session_id: "s" });
    const root = buildApp(newStore("alice"));
    setField(root, "Get agent session", "Session id", "sess-3");
    await runPanel(root, "Get agent session");
    expect(calls[0][0]).toBe("/api/sessions/sess-3");
  });

  test("add KB paper sends source ref and public project id", async () => {
    const { calls } = stubFetch({ node_id: "n" });
    const root = buildApp(newStore("alice"));
    setField(root, "Add KB paper", "Team id", "team-1");
    setField(root, "Add KB paper", "Source ref", "transformer");
    await runPanel(root, "Add KB paper");
    expect(calls[0][0]).toBe("/api/teams/team-1/knowledge/papers");
    expect(JSON.parse(calls[0][1].body as string)).toEqual({ source_ref: "transformer" });
  });

  test("search KB sends the query and parsed limit", async () => {
    const { calls } = stubFetch([]);
    const root = buildApp(newStore("alice"));
    setField(root, "Search KB", "Team id", "team-1");
    setField(root, "Search KB", "Query", "attention");
    setField(root, "Search KB", "Limit", "5");
    await runPanel(root, "Search KB");
    expect(calls[0][0]).toBe("/api/teams/team-1/knowledge/search");
    expect(JSON.parse(calls[0][1].body as string)).toEqual({ query: "attention", limit: 5 });
  });

  test("submit experiment uses the agent token and chosen variant", async () => {
    const { calls } = stubFetch({ run_id: "r" });
    const root = buildApp(newStore());
    setField(root, "Submit experiment (internal)", "Agent token", "tok");
    setField(root, "Submit experiment (internal)", "Project id", "p");
    setField(root, "Submit experiment (internal)", "Experiment id", "e");
    setField(root, "Submit experiment (internal)", "Variant (baseline/fixed)", "fixed");
    await runPanel(root, "Submit experiment (internal)");
    expect(calls[0][0]).toBe("/api/internal/experiments");
    expect((calls[0][1].headers as Record<string, string>)["X-Agent-Token"]).toBe("tok");
    expect(JSON.parse(calls[0][1].body as string).variant).toBe("fixed");
  });

  test("submit experiment defaults a non-fixed variant to baseline", async () => {
    const { calls } = stubFetch({ run_id: "r" });
    const root = buildApp(newStore());
    setField(root, "Submit experiment (internal)", "Agent token", "tok");
    setField(root, "Submit experiment (internal)", "Project id", "p");
    setField(root, "Submit experiment (internal)", "Experiment id", "e");
    setField(root, "Submit experiment (internal)", "Variant (baseline/fixed)", "whatever");
    await runPanel(root, "Submit experiment (internal)");
    expect(JSON.parse(calls[0][1].body as string).variant).toBe("baseline");
  });
});

describe("mountApp", () => {
  test("renders the console into a root element", () => {
    const root = document.createElement("div");
    mountApp(root, newStore("alice"));
    expect(root.querySelector("main.app")).not.toBeNull();
    expect(root.querySelectorAll("section.panel").length).toBeGreaterThan(5);
  });

  test("replaces existing content on mount", () => {
    const root = document.createElement("div");
    root.append(document.createElement("p"));
    mountApp(root, newStore());
    expect(root.querySelector("p")).toBeNull();
    expect(root.querySelector("main.app")).not.toBeNull();
  });

  test("is a no-op when the root is null", () => {
    expect(() => mountApp(null, newStore())).not.toThrow();
  });

  test("constructs a default session store when none is given", () => {
    const root = document.createElement("div");
    expect(() => mountApp(root)).not.toThrow();
    expect(root.querySelector("main.app")).not.toBeNull();
  });
});
