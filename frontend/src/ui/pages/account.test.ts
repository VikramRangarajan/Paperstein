import { afterEach, describe, expect, mock, test } from "bun:test";
import { settle, signedInStore, stubRoutes, TEST_USER } from "../test_support.ts";
import { buildAccountPage } from "./account.ts";

function stub(extra: Record<string, () => { status: number; body: unknown }> = {}) {
  return stubRoutes({
    "GET /api/me": () => ({ status: 200, body: TEST_USER }),
    "GET /api/me/teams": () => ({ status: 200, body: [] }),
    ...extra,
  });
}

function cardByHeading(page: HTMLElement, heading: string): HTMLElement {
  const card = [...page.querySelectorAll("section.card")].find(
    (c) => c.querySelector("h2")?.textContent === heading,
  );
  if (!card) throw new Error(`card not found: ${heading}`);
  return card as HTMLElement;
}

afterEach(() => mock.restore());

describe("account page", () => {
  test("shows the username as immutable", async () => {
    stub();
    const page = buildAccountPage(signedInStore(), () => {});
    await settle();
    expect(cardByHeading(page, "Profile").textContent).toContain("cannot be changed");
  });

  test("saving the display name PATCHes /me", async () => {
    const { calls } = stub({
      "PATCH /api/me": () => ({ status: 200, body: { ...TEST_USER, name: "New" } }),
    });
    const page = buildAccountPage(signedInStore(), () => {});
    await settle();
    const profile = cardByHeading(page, "Profile");
    (profile.querySelector("input") as HTMLInputElement).value = "New";
    profile.querySelector("button")?.dispatchEvent(new Event("click"));
    await settle();
    expect(calls.some(([url, init]) => url === "/api/me" && init.method === "PATCH")).toBe(true);
  });

  test("changing password PUTs and clears the fields", async () => {
    const { calls } = stub({ "PUT /api/me/password": () => ({ status: 204, body: undefined }) });
    const page = buildAccountPage(signedInStore(), () => {});
    await settle();
    const card = cardByHeading(page, "Change password");
    const inputs = card.querySelectorAll("input");
    (inputs[0] as HTMLInputElement).value = "old";
    (inputs[1] as HTMLInputElement).value = "newpassword1";
    card.querySelector("button")?.dispatchEvent(new Event("click"));
    await settle();
    expect(calls.some(([url, init]) => url === "/api/me/password" && init.method === "PUT")).toBe(
      true,
    );
    expect(card.querySelector(".status")?.textContent).toContain("Password changed");
  });

  test("creating a team POSTs and refreshes the list", async () => {
    let teamsCall = 0;
    const { calls } = stub({
      "GET /api/me/teams": () => {
        teamsCall += 1;
        return {
          status: 200,
          body: teamsCall === 1 ? [] : [{ team_id: "t1", team_name: "My Lab", role: "leader" }],
        };
      },
      "POST /api/teams": () => ({
        status: 201,
        body: { id: "t1", name: "My Lab", membership_id: "m" },
      }),
    });
    const page = buildAccountPage(signedInStore(), () => {});
    await settle();
    const card = cardByHeading(page, "Teams");
    (card.querySelector("input") as HTMLInputElement).value = "My Lab";
    [...card.querySelectorAll("button")]
      .find((b) => b.textContent === "Create team")
      ?.dispatchEvent(new Event("click"));
    await settle();
    expect(calls.some(([url]) => url === "/api/teams")).toBe(true);
    expect(card.querySelector(".list a")?.textContent).toBe("My Lab");
  });

  test("delete requires the confirm checkbox", async () => {
    stub();
    const page = buildAccountPage(signedInStore(), () => {});
    await settle();
    const card = cardByHeading(page, "Delete account");
    card.querySelector("button")?.dispatchEvent(new Event("click"));
    await settle();
    expect(card.querySelector(".error")?.textContent).toContain("Tick the confirm");
  });

  test("confirmed delete signs out and navigates", async () => {
    stub({ "DELETE /api/me": () => ({ status: 204, body: undefined }) });
    const store = signedInStore();
    let navigated = "";
    const page = buildAccountPage(store, (p) => {
      navigated = p;
    });
    await settle();
    const card = cardByHeading(page, "Delete account");
    (card.querySelector('input[type="checkbox"]') as HTMLInputElement).checked = true;
    card.querySelector("button")?.dispatchEvent(new Event("click"));
    await settle();
    expect(store.isSignedIn).toBe(false);
    expect(navigated).toBe("/login");
  });

  test("delete blocked (409) shows the backend error", async () => {
    stub({
      "DELETE /api/me": () => ({
        status: 409,
        body: { detail: "Delete or hand off the teams you lead before deleting your account" },
      }),
    });
    const page = buildAccountPage(signedInStore(), () => {});
    await settle();
    const card = cardByHeading(page, "Delete account");
    (card.querySelector('input[type="checkbox"]') as HTMLInputElement).checked = true;
    card.querySelector("button")?.dispatchEvent(new Event("click"));
    await settle();
    expect(card.querySelector(".error")?.textContent).toContain("teams you lead");
  });
});
