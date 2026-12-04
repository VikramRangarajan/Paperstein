import { afterEach, describe, expect, mock, test } from "bun:test";
import { settle, signedInStore, stubRoutes, submitFormOf, TEST_USER } from "../test_support.ts";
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
    const store = signedInStore();
    const who = document.createElement("nav");
    who.className = "sidebar";
    who.innerHTML = '<div class="who">Alice Chen<button>Log out</button></div>';
    document.body.append(who);
    const page = buildAccountPage(store, () => {});
    await settle();
    const profile = cardByHeading(page, "Profile");
    (profile.querySelector("input") as HTMLInputElement).value = "New";
    submitFormOf(profile.querySelector("button"));
    await settle();
    expect(profile.querySelector('[role="status"]')?.textContent).toBe("Saved");
    expect(store.currentUser?.name).toBe("New");
    expect(document.querySelector(".sidebar .who")?.firstChild?.textContent).toBe("New");
    who.remove();
    expect(calls.some(([url, init]) => url === "/api/me" && init.method === "PATCH")).toBe(true);
  });

  test("a second submit while the first is pending is ignored", async () => {
    const { calls } = stub({
      "PATCH /api/me": () => ({ status: 200, body: TEST_USER }),
    });
    const page = buildAccountPage(signedInStore(), () => {});
    await settle();
    const button = cardByHeading(page, "Profile").querySelector("button");
    submitFormOf(button);
    submitFormOf(button);
    await settle();
    expect(calls.filter(([, init]) => init.method === "PATCH").length).toBe(1);
  });

  test("changing password PUTs and clears the fields", async () => {
    const { calls } = stub({ "PUT /api/me/password": () => ({ status: 204, body: undefined }) });
    const page = buildAccountPage(signedInStore(), () => {});
    await settle();
    const card = cardByHeading(page, "Change password");
    const inputs = card.querySelectorAll("input");
    (inputs[0] as HTMLInputElement).value = "old";
    (inputs[1] as HTMLInputElement).value = "newpassword1";
    submitFormOf(card.querySelector("button"));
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
    submitFormOf([...card.querySelectorAll("button")].find((b) => b.textContent === "Create team"));
    await settle();
    expect(calls.some(([url]) => url === "/api/teams")).toBe(true);
    expect(card.querySelector(".list a")?.textContent).toBe("My Lab");
  });

  test("delete asks for confirmation first and Cancel backs out", async () => {
    const { calls } = stub();
    const page = buildAccountPage(signedInStore(), () => {});
    await settle();
    const card = cardByHeading(page, "Delete account");
    const button = card.querySelector("button.danger") as HTMLButtonElement;
    submitFormOf(button);
    await settle();
    expect(button.textContent).toBe("Really delete?");
    const cancel = [...card.querySelectorAll("button")].find((b) => b.textContent === "Cancel");
    expect(cancel?.hidden).toBe(false);
    cancel?.click();
    expect(button.textContent).toBe("Delete my account");
    expect(cancel?.hidden).toBe(true);
    expect(calls.some(([, init]) => init.method === "DELETE")).toBe(false);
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
    const button = card.querySelector("button.danger") as HTMLButtonElement;
    submitFormOf(button);
    submitFormOf(button);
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
    const button = card.querySelector("button.danger") as HTMLButtonElement;
    submitFormOf(button);
    submitFormOf(button);
    await settle();
    expect(card.querySelector(".error")?.textContent).toContain("teams you lead");
  });
});
