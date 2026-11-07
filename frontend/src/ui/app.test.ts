import { afterEach, describe, expect, mock, test } from "bun:test";
import type { CurrentUserResponse } from "../api/types.ts";
import { mountApp, render, restoreSession } from "./app.ts";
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

const USER: CurrentUserResponse = { id: "u", name: "Alice Chen", username: "alice" };

/** Stub fetch; routes /me and /me/teams, everything else empties. */
function stubFetch(meStatus = 200): void {
  globalThis.fetch = mock((url: string) => {
    const body = url.endsWith("/me") ? USER : [];
    return Promise.resolve(
      new Response(JSON.stringify(body), {
        status: url.endsWith("/me") ? meStatus : 200,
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

describe("render", () => {
  test("shows the login screen when signed out", () => {
    const root = document.createElement("div");
    render(root, newStore());
    expect(root.querySelector("main.login")).not.toBeNull();
    expect(root.querySelector(".current")).toBeNull();
  });

  test("shows the console when signed in", () => {
    stubFetch();
    const store = newStore();
    store.signIn("jwt", USER);
    const root = document.createElement("div");
    render(root, store);
    expect(root.querySelector("main.app")).not.toBeNull();
    expect(root.querySelector("main.login")).toBeNull();
    expect(root.querySelector(".current")?.textContent).toContain("Alice Chen");
  });
});

describe("restoreSession", () => {
  test("signs in when a persisted token still resolves", async () => {
    stubFetch();
    const storage = new FakeStorage();
    storage.setItem("paperstein.token", "jwt-persisted");
    const store = new SessionStore(storage);

    await restoreSession(store);

    expect(store.isSignedIn).toBe(true);
    expect(store.currentUser).toEqual(USER);
  });

  test("clears an expired/invalid token", async () => {
    stubFetch(401);
    const storage = new FakeStorage();
    storage.setItem("paperstein.token", "jwt-expired");
    const store = new SessionStore(storage);

    await restoreSession(store);

    expect(store.isSignedIn).toBe(false);
    expect(store.accessToken).toBe("");
  });

  test("does nothing without a token", async () => {
    const store = newStore();
    await restoreSession(store);
    expect(store.isSignedIn).toBe(false);
  });

  test("does nothing when already signed in", async () => {
    const store = newStore();
    store.signIn("jwt", USER);
    await restoreSession(store);
    expect(store.isSignedIn).toBe(true);
  });
});

describe("mountApp", () => {
  test("is a no-op when the root is null", async () => {
    await expect(mountApp(null, newStore())).resolves.toBeUndefined();
  });

  test("renders login, then swaps to the console on sign-in", async () => {
    stubFetch();
    const store = newStore();
    const root = document.createElement("div");
    await mountApp(root, store);
    expect(root.querySelector("main.login")).not.toBeNull();

    store.signIn("jwt", USER);
    expect(root.querySelector("main.app")).not.toBeNull();
    expect(root.querySelector("main.login")).toBeNull();

    store.signOut();
    expect(root.querySelector("main.login")).not.toBeNull();
    expect(root.querySelector(".current")).toBeNull();
  });

  test("restores a persisted session on mount", async () => {
    stubFetch();
    const storage = new FakeStorage();
    storage.setItem("paperstein.token", "jwt-persisted");
    const store = new SessionStore(storage);
    const root = document.createElement("div");

    await mountApp(root, store);

    expect(root.querySelector("main.app")).not.toBeNull();
  });

  test("constructs a default session store when none is given", async () => {
    const root = document.createElement("div");
    await mountApp(root);
    // Default store is signed out with no token, so the login screen renders.
    expect(root.querySelector("main.login")).not.toBeNull();
  });
});
