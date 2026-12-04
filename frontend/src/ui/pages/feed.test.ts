import { afterEach, describe, expect, mock, test } from "bun:test";
import { settle, signedInStore, stubRoutes } from "../test_support.ts";
import { buildFeedPage, matchesQuery, reproducedLabel, sortItems } from "./feed.ts";

const TEAMS = {
  "GET /api/me/teams": () => ({
    status: 200,
    body: [{ team_id: "t1", team_name: "Lab", role: "leader" }],
  }),
};

const BASE = {
  team_name: "Lab",
  paper_title: null,
  created_at: "2025-01-01T00:00:00Z",
  repo_url: null,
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
            team_name: "Lab",
            paper_title: "Attention Is All",
            created_at: "2025-03-01T00:00:00Z",
            repo_url: null,
            reproduced_count: 2,
            experiment_count: 3,
          },
          { ...BASE, id: "p2", name: "Beta", status: "failed", kb_add_count: 1 },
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
    const base = { ...BASE, id: "p", name: "P", status: "completed" as const, kb_add_count: 0 };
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
      body: [{ ...BASE, id: "p1", name: "Alpha", status: "completed", kb_add_count: 0 }],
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

  const BROWSE = [
    {
      ...BASE,
      id: "a",
      name: "Alpha",
      status: "completed",
      kb_add_count: 1,
      team_name: "Zeta Lab",
      paper_title: "Bag of Tricks",
      created_at: "2025-01-01T00:00:00Z",
      reproduced_count: 1,
      experiment_count: 4,
    },
    {
      ...BASE,
      id: "b",
      name: "Beta",
      status: "failed",
      kb_add_count: 5,
      team_name: "Ada Group",
      paper_title: "Beta",
      created_at: "2025-03-01T00:00:00Z",
    },
    {
      ...BASE,
      id: "c",
      name: "Gamma",
      status: "completed",
      kb_add_count: 3,
      team_name: "Ada Group",
      paper_title: "Deep Nets",
      created_at: "2025-02-01T00:00:00Z",
      reproduced_count: 3,
      experiment_count: 4,
    },
    {
      ...BASE,
      id: "d",
      name: "Delta",
      status: "completed",
      kb_add_count: 0,
      created_at: "2025-04-01T00:00:00Z",
      reproduced_count: 3,
      experiment_count: 4,
    },
  ];

  async function browse() {
    stubRoutes({ ...TEAMS, "GET /api/feed": () => ({ status: 200, body: BROWSE }) });
    const page = buildFeedPage(signedInStore());
    await settle();
    return page;
  }
  const names = (page: HTMLElement) =>
    [...page.querySelectorAll(".list li .feed-main a")].map((a) => a.textContent);
  const count = (page: HTMLElement) => page.querySelector(".feed-count")?.textContent;
  function setControl(page: HTMLElement, label: string, value: string, event = "change") {
    const control = [...page.querySelectorAll("label.feed-control")]
      .find((l) => l.querySelector("span")?.textContent === label)
      ?.querySelector("input,select") as HTMLInputElement;
    control.value = value;
    control.dispatchEvent(new Event(event));
  }

  test("has a heading, description and labelled controls", async () => {
    const page = await browse();
    expect(page.querySelector("h1")?.textContent).toBe("Public projects");
    expect(page.textContent).toContain("Reproductions any team has made public.");
    expect(
      [...page.querySelectorAll("label.feed-control > span")].map((s) => s.textContent),
    ).toEqual(["Search", "Status", "Sort by"]);
    expect(count(page)).toBe("4 public projects");
  });

  test("default sort is reproduced fraction, then count; no report last", async () => {
    const page = await browse();
    // Gamma/Delta 3/4 (tie keeps server order... Gamma before Delta), Alpha 1/4, Beta none.
    expect(names(page)).toEqual(["Gamma", "Delta", "Alpha", "Beta"]);
  });

  test("sorts by newest and by most saved", async () => {
    const page = await browse();
    setControl(page, "Sort by", "newest");
    expect(names(page)).toEqual(["Delta", "Beta", "Gamma", "Alpha"]);
    setControl(page, "Sort by", "saved");
    expect(names(page)).toEqual(["Beta", "Gamma", "Alpha", "Delta"]);
    setControl(page, "Sort by", "reproduced");
    expect(names(page)[0]).toBe("Gamma");
  });

  test("search matches name, paper title and team, case-insensitively", async () => {
    const page = await browse();
    setControl(page, "Search", "ALPH", "input");
    expect(names(page)).toEqual(["Alpha"]);
    expect(count(page)).toBe("1 of 4 match");
    setControl(page, "Search", "deep nets", "input");
    expect(names(page)).toEqual(["Gamma"]);
    setControl(page, "Search", "ada group", "input");
    expect(names(page)).toEqual(["Gamma", "Beta"]);
    setControl(page, "Search", "", "input");
    expect(count(page)).toBe("4 public projects");
  });

  test("status filter lists only present statuses and filters", async () => {
    const page = await browse();
    const status = [...page.querySelectorAll("label.feed-control select")][0] as HTMLSelectElement;
    expect([...status.options].map((o) => o.textContent)).toEqual(["All", "Completed", "Failed"]);
    setControl(page, "Status", "failed");
    expect(names(page)).toEqual(["Beta"]);
    expect(count(page)).toBe("1 of 4 match");
    setControl(page, "Status", "completed");
    setControl(page, "Search", "zeta", "input");
    expect(names(page)).toEqual(["Alpha"]);
  });

  test("shows an empty state when nothing matches", async () => {
    const page = await browse();
    setControl(page, "Search", "nope", "input");
    expect(page.querySelector(".empty")?.textContent).toContain("No public projects match");
    expect(count(page)).toBe("0 of 4 match");
  });

  test("rows show paper title only when it differs, team, date and reproduced", async () => {
    const page = await browse();
    const rows = [...page.querySelectorAll(".list li")];
    const byName = (n: string) => rows.find((r) => r.querySelector("a")?.textContent === n);
    expect(byName("Alpha")?.querySelector(".feed-paper")?.textContent).toBe("Bag of Tricks");
    expect(byName("Alpha")?.querySelector(".feed-team")?.textContent).toBe("Zeta Lab");
    expect(byName("Alpha")?.querySelector(".reproduced-count")?.textContent).toBe("1/4 reproduced");
    expect(byName("Alpha")?.querySelector(".feed-date")?.textContent).toBe(
      new Date("2025-01-01T00:00:00Z").toLocaleDateString(),
    );
    expect(byName("Alpha")?.textContent).toContain("completed");
    expect(byName("Beta")?.querySelector(".feed-paper")).toBeNull();
    expect(byName("Beta")?.querySelector(".reproduced-count")).toBeNull();
    expect(byName("Delta")?.querySelector(".feed-paper")).toBeNull();
  });

  test("unknown statuses are still filterable", async () => {
    stubRoutes({
      ...TEAMS,
      "GET /api/feed": () => ({
        status: 200,
        body: [{ ...BASE, id: "z", name: "Zed", status: "weird", kb_add_count: 0 }],
      }),
    });
    const page = buildFeedPage(signedInStore());
    await settle();
    expect(count(page)).toBe("1 public project");
  });

  test("helpers sort and match", () => {
    const item = { ...BASE, id: "i", name: "N", status: "completed" as const, kb_add_count: 0 };
    expect(matchesQuery(item, " lab ")).toBe(true);
    expect(sortItems([item], "saved")).toEqual([item]);
  });
});
