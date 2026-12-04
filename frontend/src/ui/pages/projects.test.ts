import { afterEach, describe, expect, mock, test } from "bun:test";
import { settle, signedInStore, stubRoutes } from "../test_support.ts";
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

afterEach(() => mock.restore());

describe("projects page", () => {
  test("lists all my projects as links", async () => {
    stub();
    const page = buildProjectsPage(signedInStore());
    await settle();
    const names = [...page.querySelectorAll(".list a")].map((a) => a.textContent);
    expect(names).toEqual(["Attention", "ResNet"]);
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
    const page = buildProjectsPage(signedInStore());
    await settle();
    const teamSelect = page.querySelector("select") as HTMLSelectElement;
    teamSelect.value = "t-vis";
    const nameInput = page.querySelectorAll('input[type="text"]')[0] as HTMLInputElement;
    nameInput.value = "New Project";
    [...page.querySelectorAll("button")]
      .find((b) => b.textContent === "Submit project")
      ?.dispatchEvent(new Event("click"));
    await settle();
    expect(calls.some(([url]) => url === "/api/teams/t-vis/projects")).toBe(true);
  });

  test("submitting without a team shows an error", async () => {
    stub();
    const page = buildProjectsPage(signedInStore());
    await settle();
    [...page.querySelectorAll("button")]
      .find((b) => b.textContent === "Submit project")
      ?.dispatchEvent(new Event("click"));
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
    expect(page.querySelector(".hint")?.textContent).toContain("Create a team first");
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
