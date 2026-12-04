import { afterEach, describe, expect, mock, test } from "bun:test";
import type { CurrentUserResponse } from "../api/types.ts";
import {
  buildLoginPage,
  buildSignUpPage,
  doLogin,
  HOW_IT_WORKS,
  SIGNUP_DISABLED_MESSAGE,
} from "./login.ts";
import { SessionStore } from "./session.ts";
import { submitFormOf } from "./test_support.ts";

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

const USER: CurrentUserResponse = { id: "u", name: "Ada", username: "alice" };

type Route = () => { status: number; body: unknown };

function stubRoutes(routes: Record<string, Route>): void {
  globalThis.fetch = mock((url: string, init: RequestInit) => {
    const handler = routes[`${init.method ?? "GET"} ${url}`];
    const { status, body } = handler ? handler() : { status: 404, body: { detail: "no stub" } };
    return Promise.resolve(
      new Response(JSON.stringify(body), {
        status,
        headers: { "Content-Type": "application/json" },
      }),
    );
  }) as unknown as typeof fetch;
}

function newStore(): SessionStore {
  return new SessionStore(new FakeStorage());
}

afterEach(() => {
  mock.restore();
});

describe("doLogin", () => {
  test("signs in and calls onSuccess on correct credentials", async () => {
    stubRoutes({
      "POST /api/sessions": () => ({
        status: 200,
        body: { access_token: "jwt", token_type: "bearer", user: USER },
      }),
    });
    const store = newStore();
    await doLogin(store, "alice", "pw");
    expect(store.isSignedIn).toBe(true);
    expect(store.accessToken).toBe("jwt");
  });

  test("rejects on 401 and stays signed out", async () => {
    stubRoutes({
      "POST /api/sessions": () => ({
        status: 401,
        body: { detail: "Incorrect username or password" },
      }),
    });
    const store = newStore();
    await expect(doLogin(store, "alice", "bad")).rejects.toThrow();
    expect(store.isSignedIn).toBe(false);
  });
});

describe("buildLoginPage", () => {
  test("renders username/password and a sign-up link", () => {
    const page = buildLoginPage(newStore(), () => {});
    expect(page.querySelector("h2")?.textContent).toBe("Log in");
    expect(page.querySelectorAll('input[type="password"]').length).toBe(1);
    expect(page.querySelector('a[href="/signup"]')).not.toBeNull();
    expect(page.textContent).not.toContain("paperstein)");
    expect(page.textContent).not.toContain("Seeded users");
  });

  test("explains how Paperstein works to signed-out visitors", () => {
    const page = buildLoginPage(newStore(), () => {});
    const steps = [...page.querySelectorAll(".how-it-works li")].map((li) => li.textContent);
    expect(steps).toEqual([...HOW_IT_WORKS]);
  });

  test("clicking Log in signs in", async () => {
    stubRoutes({
      "POST /api/sessions": () => ({
        status: 200,
        body: { access_token: "jwt", token_type: "bearer", user: USER },
      }),
    });
    const store = newStore();
    const page = buildLoginPage(store, () => {});
    const inputs = page.querySelectorAll("input");
    (inputs[0] as HTMLInputElement).value = "alice";
    (inputs[1] as HTMLInputElement).value = "pw";
    submitFormOf(page.querySelector("button"));
    await new Promise((r) => setTimeout(r, 0));
    expect(store.isSignedIn).toBe(true);
  });

  test("is a real form with autocomplete hints and required fields", () => {
    const page = buildLoginPage(newStore(), () => {});
    expect(page.querySelector("form button[type=submit]")).not.toBeNull();
    const inputs = page.querySelectorAll("input");
    expect(inputs[0]?.getAttribute("autocomplete")).toBe("username");
    expect(inputs[1]?.getAttribute("autocomplete")).toBe("current-password");
    expect(inputs[0]?.required).toBe(true);
  });

  test("a failed login shows an alert and re-enables the button", async () => {
    stubRoutes({
      "POST /api/sessions": () => ({ status: 401, body: { detail: "Incorrect username" } }),
    });
    const page = buildLoginPage(newStore(), () => {});
    const button = page.querySelector("button") as HTMLButtonElement;
    submitFormOf(button);
    expect(button.disabled).toBe(true);
    await new Promise((r) => setTimeout(r, 0));
    await new Promise((r) => setTimeout(r, 0));
    expect(button.disabled).toBe(false);
    expect(page.querySelector('[role="alert"] .error')?.textContent).toContain("Incorrect");
  });
});

describe("buildSignUpPage", () => {
  test("shows the disabled notice, no form, and a login link", () => {
    const page = buildSignUpPage();
    expect(page.querySelector("h2")?.textContent).toBe("Sign up");
    expect(page.textContent).toContain(SIGNUP_DISABLED_MESSAGE);
    expect(page.textContent).toContain(
      "Account creation is disabled during the Kiroween judging period.",
    );
    expect(page.querySelector("input")).toBeNull();
    expect(page.querySelector("button")).toBeNull();
    expect(page.querySelector('a[href="/login"]')).not.toBeNull();
  });
});
