import { afterEach, describe, expect, mock, test } from "bun:test";
import { setSubmissionsDisabledReason } from "../config.ts";
import { settle, signedInStore, stubRoutes, submitFormOf } from "../test_support.ts";
import { buildProjectsPage } from "./projects.ts";

const TEAMS = [
  { team_id: "t-vis", team_name: "Vision Lab", role: "leader" },
  { team_id: "t-nlp", team_name: "NLP Group", role: "member" },
];
const PROJECTS = [
  { id: "p1", name: "Attention", status: "completed", team_id: "t-nlp" },
  { id: "p2", name: "ResNet", status: "failed", team_id: "t-vis" },
];

function stub(extra: Record<string, () => { status: number; body: unknown }> = {}) {
  return stubRoutes({
    "GET /api/me/projects": () => ({ status: 200, body: PROJECTS }),
    "GET /api/me/teams": () => ({ status: 200, body: TEAMS }),
    ...extra,
  });
}

afterEach(() => {
  setSubmissionsDisabledReason(null);
  mock.restore();
});

describe("projects page", () => {
  test("lists all my projects as links", async () => {
    stub();
    const page = buildProjectsPage(signedInStore());
    await settle();
    const names = [...page.querySelectorAll(".list a")].map((a) => a.textContent);
    expect(names).toEqual(["Attention", "ResNet"]);
  });

  test("lists active projects first, then by name, and fetches once", async () => {
    const { calls } = stub({
      "GET /api/me/projects": () => ({
        status: 200,
        body: [
          { id: "a", name: "Zeta", status: "running", team_id: "t-vis" },
          { id: "b", name: "Beta", status: "completed", team_id: "ghost" },
          { id: "c", name: "Alpha", status: "failed", team_id: "ghost" },
          { id: "d", name: "Omega", status: "submitted", team_id: "t-vis" },
        ],
      }),
    });
    const page = buildProjectsPage(signedInStore());
    await settle();
    expect([...page.querySelectorAll(".list a")].map((a) => a.textContent)).toEqual([
      "Omega",
      "Zeta",
      "Alpha",
      "Beta",
    ]);
    const toggle = page.querySelector(".page-head button") as HTMLButtonElement;
    toggle.dispatchEvent(new Event("click"));
    await settle();
    expect([...page.querySelectorAll(".group h3")].map((h) => h.textContent)).toEqual([
      "Unknown team",
      "Vision Lab",
    ]);
    expect(calls.filter(([url]) => url === "/api/me/projects")).toHaveLength(1);
    expect(calls.filter(([url]) => url === "/api/me/teams")).toHaveLength(1);
  });

  test("group-by-team toggles grouped rendering", async () => {
    stub();
    const page = buildProjectsPage(signedInStore());
    await settle();
    const toggle = [...page.querySelectorAll("button")].find(
      (b) => b.textContent === "Group by team",
    ) as HTMLButtonElement;
    toggle.dispatchEvent(new Event("click"));
    await settle();
    // Grouped view shows team-name headings.
    const headings = [...page.querySelectorAll(".group h3")].map((h) => h.textContent);
    expect(headings).toEqual(["NLP Group", "Vision Lab"]);
    expect(toggle.textContent).toBe("Show flat list");
    // Toggle back to flat.
    toggle.dispatchEvent(new Event("click"));
    await settle();
    expect(page.querySelectorAll(".group").length).toBe(0);
  });

  test("submitting a project posts to the chosen team and refreshes", async () => {
    const { calls } = stub({
      "POST /api/teams/t-vis/projects": () => ({
        status: 201,
        body: { id: "p3", status: "submitted" },
      }),
    });
    const went: string[] = [];
    const page = buildProjectsPage(signedInStore(), (p) => went.push(p));
    await settle();
    const teamSelect = page.querySelector("select") as HTMLSelectElement;
    teamSelect.value = "t-vis";
    const nameInput = page.querySelectorAll('input[type="text"]')[0] as HTMLInputElement;
    nameInput.value = "New Project";
    submitFormOf(
      [...page.querySelectorAll("button")].find((b) => b.textContent === "Submit project"),
    );
    await settle();
    expect(calls.some(([url]) => url === "/api/teams/t-vis/projects")).toBe(true);
    expect(went).toEqual(["/projects/p3"]);
  });

  test("the default navigation pushes the path and fires popstate", async () => {
    stub({
      "POST /api/teams/t-vis/projects": () => ({
        status: 201,
        body: { id: "p3", status: "submitted" },
      }),
    });
    const page = buildProjectsPage(signedInStore());
    await settle();
    let popped = false;
    globalThis.addEventListener("popstate", () => {
      popped = true;
    });
    (page.querySelector("select") as HTMLSelectElement).value = "t-vis";
    submitFormOf(
      [...page.querySelectorAll("button")].find((b) => b.textContent === "Submit project"),
    );
    await settle();
    expect(popped).toBe(true);
  });

  test("submitting without a team shows an error", async () => {
    stub();
    const page = buildProjectsPage(signedInStore());
    await settle();
    submitFormOf(
      [...page.querySelectorAll("button")].find((b) => b.textContent === "Submit project"),
    );
    await settle();
    expect(page.querySelector(".error")?.textContent).toContain("Pick a team");
  });

  test("shows empty state when there are no projects", async () => {
    stubRoutes({
      "GET /api/me/projects": () => ({ status: 200, body: [] }),
      "GET /api/me/teams": () => ({ status: 200, body: [] }),
    });
    const page = buildProjectsPage(signedInStore());
    await settle();
    expect(page.querySelector(".empty")?.textContent).toContain("No experiments on the slab yet");
    // With no teams, the submit form shows the create-a-team hint.
    expect(page.querySelector(".submit-region .hint")?.textContent).toContain(
      "Create a team first",
    );
  });

  test("links to the public project browser", async () => {
    stubRoutes({
      "GET /api/me/projects": () => ({ status: 200, body: [] }),
      "GET /api/me/teams": () => ({ status: 200, body: [] }),
    });
    const page = buildProjectsPage(signedInStore());
    await settle();
    expect(page.querySelector('a[href="/"]')?.textContent).toBe("Browse public projects");
  });

  test("grouped empty state when no projects", async () => {
    stubRoutes({
      "GET /api/me/projects": () => ({ status: 200, body: [] }),
      "GET /api/me/teams": () => ({ status: 200, body: TEAMS }),
    });
    const page = buildProjectsPage(signedInStore());
    await settle();
    const toggle = [...page.querySelectorAll("button")].find(
      (b) => b.textContent === "Group by team",
    ) as HTMLButtonElement;
    toggle.dispatchEvent(new Event("click"));
    await settle();
    expect(page.querySelector(".empty")).not.toBeNull();
  });
});

describe("projects page when submissions are disabled", () => {
  const MESSAGE = "New reproductions can't run here. Browse them on Home.";

  test("replaces the form with a card that links Home", async () => {
    setSubmissionsDisabledReason(MESSAGE);
    const page = buildProjectsPage(signedInStore());
    stub();
    await settle();
    expect(page.querySelector("form")).toBeNull();
    const card = page.querySelector(".submit-region .card");
    expect(card?.textContent).toContain(MESSAGE);
    const home = card?.querySelector("a");
    expect(home?.textContent).toBe("Home");
    expect(home?.getAttribute("href")).toBe("/");
  });

  test("shows a reason without a trailing Home as plain text", async () => {
    setSubmissionsDisabledReason("Closed.");
    stub();
    const page = buildProjectsPage(signedInStore());
    await settle();
    expect(page.querySelector(".submit-region .card")?.textContent).toContain("Closed.");
    expect(page.querySelector(".submit-region .card a")).toBeNull();
  });

  test("a 503 from submit shows the server's detail, not the unreachable copy", async () => {
    stub({
      "POST /api/teams/t-vis/projects": () => ({
        status: 503,
        body: { detail: "Submissions are closed." },
      }),
    });
    const page = buildProjectsPage(signedInStore());
    await settle();
    (page.querySelector("select") as HTMLSelectElement).value = "t-vis";
    (page.querySelectorAll('input[type="text"]')[0] as HTMLInputElement).value = "P";
    submitFormOf(
      [...page.querySelectorAll("button")].find((b) => b.textContent === "Submit project"),
    );
    await settle();
    expect(page.querySelector(".error")?.textContent).toBe("Submissions are closed.");
  });
});
