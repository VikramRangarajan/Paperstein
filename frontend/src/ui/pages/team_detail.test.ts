import { afterEach, describe, expect, mock, test } from "bun:test";
import { settle, signedInStore, stubRoutes } from "../test_support.ts";
import { buildTeamDetailPage } from "./team_detail.ts";

const TEAM = { id: "t1", name: "Vision Lab", role: "leader" };
const MEMBERS = [
  { user_id: "u-lead", name: "Alice", username: "alice", role: "leader" },
  { user_id: "u-mem", name: "Bob", username: "bob", role: "member" },
];

function stub(extra: Record<string, () => { status: number; body: unknown }> = {}) {
  return stubRoutes({
    "GET /api/teams/t1": () => ({ status: 200, body: TEAM }),
    "GET /api/teams/t1/members": () => ({ status: 200, body: MEMBERS }),
    ...extra,
  });
}

afterEach(() => mock.restore());

describe("team detail page", () => {
  test("lists members; a Remove button only for non-leaders", async () => {
    stub();
    const page = buildTeamDetailPage(signedInStore(), "t1", () => {});
    await settle();
    const rows = [...page.querySelectorAll(".list li")];
    expect(rows.length).toBe(2);
    // Leader row has no Remove button; member row does.
    const buttons = rows.map((r) => r.querySelector("button")?.textContent ?? null);
    expect(buttons).toEqual([null, "Remove"]);
  });

  test("links to the team's knowledge base", async () => {
    stub();
    const page = buildTeamDetailPage(signedInStore(), "t1", () => {});
    await settle();
    expect(page.querySelector('a[href="/teams/t1/knowledge"]')).not.toBeNull();
  });

  test("adding a member POSTs by username and refreshes", async () => {
    const { calls } = stub({
      "POST /api/teams/t1/members": () => ({
        status: 201,
        body: { user_id: "u-new", name: "Carol", username: "carol", role: "member" },
      }),
    });
    const page = buildTeamDetailPage(signedInStore(), "t1", () => {});
    await settle();
    const addCard = [...page.querySelectorAll("section.card")].find(
      (c) => c.querySelector("h2")?.textContent === "Members",
    ) as HTMLElement;
    (addCard.querySelector("input") as HTMLInputElement).value = "carol";
    [...addCard.querySelectorAll("button")]
      .find((b) => b.textContent === "Add member")
      ?.dispatchEvent(new Event("click"));
    await settle();
    expect(
      calls.some(([url, init]) => url === "/api/teams/t1/members" && init.method === "POST"),
    ).toBe(true);
  });

  test("removing a member DELETEs", async () => {
    const { calls } = stub({
      "DELETE /api/teams/t1/members/u-mem": () => ({ status: 204, body: undefined }),
    });
    const page = buildTeamDetailPage(signedInStore(), "t1", () => {});
    await settle();
    [...page.querySelectorAll("button")]
      .find((b) => b.textContent === "Remove")
      ?.dispatchEvent(new Event("click"));
    await settle();
    expect(calls.some(([url]) => url === "/api/teams/t1/members/u-mem")).toBe(true);
  });

  test("renaming the team PATCHes", async () => {
    const { calls } = stub({
      "PATCH /api/teams/t1": () => ({ status: 200, body: { ...TEAM, name: "Renamed" } }),
    });
    const page = buildTeamDetailPage(signedInStore(), "t1", () => {});
    await settle();
    const manage = [...page.querySelectorAll("section.card")].find((c) =>
      c.querySelector("h2")?.textContent?.startsWith("Manage"),
    ) as HTMLElement;
    (manage.querySelector("input") as HTMLInputElement).value = "Renamed";
    [...manage.querySelectorAll("button")]
      .find((b) => b.textContent === "Rename team")
      ?.dispatchEvent(new Event("click"));
    await settle();
    expect(calls.some(([url, init]) => url === "/api/teams/t1" && init.method === "PATCH")).toBe(
      true,
    );
  });

  test("delete requires confirm, then DELETEs and navigates", async () => {
    const { calls } = stub({ "DELETE /api/teams/t1": () => ({ status: 204, body: undefined }) });
    let navigated = "";
    const page = buildTeamDetailPage(signedInStore(), "t1", (p) => {
      navigated = p;
    });
    await settle();
    const manage = [...page.querySelectorAll("section.card")].find((c) =>
      c.querySelector("h2")?.textContent?.startsWith("Manage"),
    ) as HTMLElement;
    const deleteBtn = [...manage.querySelectorAll("button")].find(
      (b) => b.textContent === "Delete team",
    ) as HTMLButtonElement;
    // First click without confirm → error.
    deleteBtn.dispatchEvent(new Event("click"));
    await settle();
    expect(manage.querySelector(".error")?.textContent).toContain("Tick the confirm");
    // Confirm then delete.
    (manage.querySelector('input[type="checkbox"]') as HTMLInputElement).checked = true;
    deleteBtn.dispatchEvent(new Event("click"));
    await settle();
    expect(calls.some(([url, init]) => url === "/api/teams/t1" && init.method === "DELETE")).toBe(
      true,
    );
    expect(navigated).toBe("/account");
  });
});
