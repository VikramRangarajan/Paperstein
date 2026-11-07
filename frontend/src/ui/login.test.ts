import { afterEach, describe, expect, mock, test } from "bun:test";
import type { CurrentUserResponse } from "../api/types.ts";
import { attemptLogin, attemptSignUp, buildLogin } from "./login.ts";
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

const USER: CurrentUserResponse = { id: "u", name: "Ada", username: "alice" };

type Route = (init: RequestInit) => { status: number; body: unknown };

/** Route stubbed fetch by `METHOD /api/path`; unmatched routes 404. */
function stubRoutes(routes: Record<string, Route>): { calls: Array<[string, RequestInit]> } {
  const calls: Array<[string, RequestInit]> = [];
  globalThis.fetch = mock((url: string, init: RequestInit) => {
    calls.push([url, init]);
    const handler = routes[`${init.method ?? "GET"} ${url}`];
    const { status, body } = handler ? handler(init) : { status: 404, body: { detail: "no stub" } };
    return Promise.resolve(
      new Response(JSON.stringify(body), {
        status,
        headers: { "Content-Type": "application/json" },
      }),
    );
  }) as unknown as typeof fetch;
  return { calls };
}

function newStore(): SessionStore {
  return new SessionStore(new FakeStorage());
}

afterEach(() => {
  mock.restore();
});

describe("attemptLogin", () => {
  test("signs in on correct credentials", async () => {
    stubRoutes({
      "POST /api/sessions": () => ({
        status: 200,
        body: { access_token: "jwt-ok", token_type: "bearer", user: USER },
      }),
    });
    const store = newStore();
    const status = document.createElement("div");

    await attemptLogin(store, "alice", "paperstein", status);

    expect(store.isSignedIn).toBe(true);
    expect(store.accessToken).toBe("jwt-ok");
    expect(store.currentUser).toEqual(USER);
    expect(status.querySelector(".error")).toBeNull();
  });

  test("shows an error and stays signed out on a 401", async () => {
    stubRoutes({
      "POST /api/sessions": () => ({
        status: 401,
        body: { detail: "Incorrect username or password" },
      }),
    });
    const store = newStore();
    const status = document.createElement("div");

    await attemptLogin(store, "alice", "wrong", status);

    expect(store.isSignedIn).toBe(false);
    expect(status.querySelector(".error")?.textContent).toContain("Login failed");
  });
});

describe("attemptSignUp", () => {
  test("creates the account then logs in", async () => {
    stubRoutes({
      "POST /api/users": () => ({ status: 201, body: USER }),
      "POST /api/sessions": () => ({
        status: 200,
        body: { access_token: "jwt-new", token_type: "bearer", user: USER },
      }),
    });
    const store = newStore();
    const status = document.createElement("div");

    await attemptSignUp(store, "Ada", "alice", "s3cretpw!", status);

    expect(store.isSignedIn).toBe(true);
    expect(store.accessToken).toBe("jwt-new");
  });

  test("shows an error and stays signed out when sign-up is rejected", async () => {
    stubRoutes({
      "POST /api/users": () => ({ status: 409, body: { detail: "Username already taken" } }),
    });
    const store = newStore();
    const status = document.createElement("div");

    await attemptSignUp(store, "Ada", "alice", "s3cretpw!", status);

    expect(store.isSignedIn).toBe(false);
    expect(status.querySelector(".error")?.textContent).toContain("Sign-up failed");
  });
});

describe("buildLogin", () => {
  test("renders a login form and a sign-up form", () => {
    const login = buildLogin(newStore());
    const headings = [...login.querySelectorAll("h2")].map((h) => h.textContent);
    expect(headings).toContain("Log in");
    expect(headings).toContain("Sign up");
    expect(login.querySelectorAll('input[type="password"]').length).toBe(2);
  });

  test("clicking Log in signs in", async () => {
    stubRoutes({
      "POST /api/sessions": () => ({
        status: 200,
        body: { access_token: "jwt", token_type: "bearer", user: USER },
      }),
    });
    const store = newStore();
    const login = buildLogin(store);

    const section = [...login.querySelectorAll("section")].find(
      (s) => s.querySelector("h2")?.textContent === "Log in",
    );
    const inputs = section?.querySelectorAll("input") ?? [];
    (inputs[0] as HTMLInputElement).value = "alice";
    (inputs[1] as HTMLInputElement).value = "paperstein";
    section?.querySelector("button")?.dispatchEvent(new Event("click"));
    await new Promise((resolve) => setTimeout(resolve, 0));

    expect(store.isSignedIn).toBe(true);
  });

  test("clicking Sign up creates and logs in", async () => {
    stubRoutes({
      "POST /api/users": () => ({ status: 201, body: USER }),
      "POST /api/sessions": () => ({
        status: 200,
        body: { access_token: "jwt", token_type: "bearer", user: USER },
      }),
    });
    const store = newStore();
    const login = buildLogin(store);

    const section = [...login.querySelectorAll("section")].find(
      (s) => s.querySelector("h2")?.textContent === "Sign up",
    );
    const inputs = section?.querySelectorAll("input") ?? [];
    (inputs[0] as HTMLInputElement).value = "Ada";
    (inputs[1] as HTMLInputElement).value = "ada";
    (inputs[2] as HTMLInputElement).value = "s3cretpw!";
    section?.querySelector("button")?.dispatchEvent(new Event("click"));
    await new Promise((resolve) => setTimeout(resolve, 0));
    await new Promise((resolve) => setTimeout(resolve, 0));

    expect(store.isSignedIn).toBe(true);
  });
});
