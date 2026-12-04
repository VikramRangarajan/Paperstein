import { afterEach, describe, expect, mock, test } from "bun:test";
import { settle, signedInStore, stubRoutes } from "../test_support.ts";
import { buildFeedPage, reproducedLabel } from "./feed.ts";

const TEAMS = {
  "GET /api/me/teams": () => ({
    status: 200,
    body: [{ team_id: "t1", team_name: "Lab", role: "leader" }],
  }),
};

afterEach(() => mock.restore());

describe("feed page", () => {
  test("lists public projects with status and kb count", async () => {
    stubRoutes({
      ...TEAMS,
      "GET /api/feed": () => ({
        status: 200,
        body: [
          {
            id: "p1",
            name: "Alpha",
            status: "completed",
            kb_add_count: 2,
            reproduced_count: 2,
            experiment_count: 3,
          },
          { id: "p2", name: "Beta", status: "failed", kb_add_count: 1 },
        ],
      }),
    });
    const page = buildFeedPage(signedInStore());
    await settle();
    const links = [...page.querySelectorAll(".list a")].map((a) => a.getAttribute("href"));
    expect(links).toEqual(["/projects/p1", "/projects/p2"]);
    expect([...page.querySelectorAll(".list a")].map((a) => a.textContent)).toEqual([
      "Alpha",
      "Beta",
    ]);
    expect(page.textContent).toContain("2 teams saved this");
    expect(page.textContent).toContain("1 team saved this");
    expect(page.textContent).not.toContain("Join a team");
    const counts = [...page.querySelectorAll(".reproduced-count")].map((b) => b.textContent);
    expect(counts).toEqual(["2/3 reproduced"]);
  });

  test("reproducedLabel needs a report with experiments", () => {
    const base = { id: "p", name: "P", status: "completed" as const, kb_add_count: 0 };
    expect(reproducedLabel(base)).toBeNull();
    expect(reproducedLabel({ ...base, reproduced_count: 0, experiment_count: 0 })).toBeNull();
    expect(reproducedLabel({ ...base, experiment_count: 2 })).toBe("0/2 reproduced");
  });

  test("shows an empty state with no public projects", async () => {
    stubRoutes({ ...TEAMS, "GET /api/feed": () => ({ status: 200, body: [] }) });
    const page = buildFeedPage(signedInStore());
    await settle();
    expect(page.querySelector(".empty")?.textContent).toContain("No public projects");
  });

  test("shows an error when the feed fails to load", async () => {
    stubRoutes({ ...TEAMS, "GET /api/feed": () => ({ status: 500, body: { detail: "down" } }) });
    const page = buildFeedPage(signedInStore());
    await settle();
    expect(page.querySelector(".error")?.textContent).toContain("unreachable");
  });

  const FEED = {
    "GET /api/feed": () => ({
      status: 200,
      body: [{ id: "p1", name: "Alpha", status: "completed", kb_add_count: 0 }],
    }),
  };
  const addButton = (page: HTMLElement) => page.querySelector("li button") as HTMLButtonElement;

  test("adds a public project to the chosen team's knowledge base", async () => {
    const { calls } = stubRoutes({
      ...TEAMS,
      ...FEED,
      "POST /api/teams/t1/knowledge/papers": () => ({
        status: 201,
        body: {
          node_id: "n",
          paper_id: "pp",
          knowledge_base_id: "k",
          edge_count: 0,
          repo_url: null,
        },
      }),
    });
    const page = buildFeedPage(signedInStore());
    await settle();
    addButton(page).dispatchEvent(new Event("click"));
    expect(page.querySelector("li .error")?.textContent).toContain("Choose a team");
    (page.querySelector("li select") as HTMLSelectElement).value = "t1";
    addButton(page).dispatchEvent(new Event("click"));
    await settle();
    const post = calls.find(([u]) => u.endsWith("/knowledge/papers"));
    expect(JSON.parse(post?.[1].body as string)).toEqual({ public_project_id: "p1" });
    expect(page.querySelector("li .status")?.textContent).toContain("Added");
  });

  test("shows an inline error when adding fails", async () => {
    stubRoutes({
      ...TEAMS,
      ...FEED,
      "POST /api/teams/t1/knowledge/papers": () => ({
        status: 403,
        body: { detail: "Project is not public" },
      }),
    });
    const page = buildFeedPage(signedInStore());
    await settle();
    (page.querySelector("li select") as HTMLSelectElement).value = "t1";
    addButton(page).dispatchEvent(new Event("click"));
    await settle();
    expect(page.querySelector("li .error")?.textContent).toContain("have access");
  });

  test("hints to join a team when the user has none", async () => {
    stubRoutes({ ...FEED, "GET /api/me/teams": () => ({ status: 200, body: [] }) });
    const page = buildFeedPage(signedInStore());
    await settle();
    expect(page.querySelector("li button")).toBeNull();
    expect(page.textContent).toContain("Join a team");
    expect(page.textContent?.match(/Join a team/g)).toHaveLength(1);
  });
});
