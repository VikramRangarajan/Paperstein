import { afterEach, describe, expect, mock, test } from "bun:test";
import type { CurrentUserResponse } from "../api/types.ts";
import { buildLoginPage, buildSignUpPage, doLogin, doSignUp } from "./login.ts";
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
    let went = false;
    await doLogin(store, "alice", "pw", document.createElement("div"), () => {
      went = true;
    });
    expect(store.isSignedIn).toBe(true);
    expect(store.accessToken).toBe("jwt");
    expect(went).toBe(true);
  });

  test("shows an error and does not navigate on 401", async () => {
    stubRoutes({
      "POST /api/sessions": () => ({
        status: 401,
        body: { detail: "Incorrect username or password" },
      }),
    });
    const store = newStore();
    const status = document.createElement("div");
    let went = false;
    await doLogin(store, "alice", "bad", status, () => {
      went = true;
    });
    expect(store.isSignedIn).toBe(false);
    expect(went).toBe(false);
    expect(status.querySelector(".error")?.textContent).toContain("Incorrect");
  });
});

describe("doSignUp", () => {
  test("creates the account then logs in", async () => {
    stubRoutes({
      "POST /api/users": () => ({ status: 201, body: USER }),
      "POST /api/sessions": () => ({
        status: 200,
        body: { access_token: "jwt2", token_type: "bearer", user: USER },
      }),
    });
    const store = newStore();
    await doSignUp(store, "Ada", "alice", "s3cretpw!", document.createElement("div"), () => {});
    expect(store.accessToken).toBe("jwt2");
  });

  test("shows an error when sign-up is rejected", async () => {
    stubRoutes({
      "POST /api/users": () => ({ status: 409, body: { detail: "Username already taken" } }),
    });
    const store = newStore();
    const status = document.createElement("div");
    await doSignUp(store, "Ada", "alice", "s3cretpw!", status, () => {});
    expect(store.isSignedIn).toBe(false);
    expect(status.querySelector(".error")?.textContent).toContain("already taken");
  });
});

describe("buildLoginPage", () => {
  test("renders username/password and a sign-up link", () => {
    const page = buildLoginPage(newStore(), () => {});
    expect(page.querySelector("h2")?.textContent).toBe("Log in");
    expect(page.querySelectorAll('input[type="password"]').length).toBe(1);
    expect(page.querySelector('a[href="/signup"]')).not.toBeNull();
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
    page.querySelector("button")?.dispatchEvent(new Event("click"));
    await new Promise((r) => setTimeout(r, 0));
    expect(store.isSignedIn).toBe(true);
  });
});

describe("buildSignUpPage", () => {
  test("renders the fields and a login link", () => {
    const page = buildSignUpPage(newStore(), () => {});
    expect(page.querySelector("h2")?.textContent).toBe("Sign up");
    expect(page.querySelectorAll("input").length).toBe(3);
    expect(page.querySelector('a[href="/login"]')).not.toBeNull();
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
    const page = buildSignUpPage(store, () => {});
    const inputs = page.querySelectorAll("input");
    (inputs[0] as HTMLInputElement).value = "Ada";
    (inputs[1] as HTMLInputElement).value = "ada";
    (inputs[2] as HTMLInputElement).value = "s3cretpw!";
    page.querySelector("button")?.dispatchEvent(new Event("click"));
    await new Promise((r) => setTimeout(r, 0));
    await new Promise((r) => setTimeout(r, 0));
    expect(store.isSignedIn).toBe(true);
  });
});
