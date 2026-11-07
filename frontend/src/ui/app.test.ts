import { afterEach, describe, expect, mock, test } from "bun:test";
import type { CurrentUserResponse } from "../api/types.ts";
import { mountApp, render } from "./app.ts";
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

const USER: CurrentUserResponse = { id: "u", name: "Alice Chen", auth_reference: "alice" };

/** Stub fetch so the console's initial /me/teams load resolves to empty. */
function stubEmptyTeams(): void {
  globalThis.fetch = mock(() =>
    Promise.resolve(
      new Response(JSON.stringify([]), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      }),
    ),
  ) as unknown as typeof fetch;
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
    expect(root.querySelector("section.login")).not.toBeNull();
    expect(root.querySelector("main.app")).toBeNull();
  });

  test("shows the console when signed in", () => {
    stubEmptyTeams();
    const store = newStore();
    store.signIn("alice", USER);
    const root = document.createElement("div");
    render(root, store);
    expect(root.querySelector("main.app")).not.toBeNull();
    expect(root.querySelector("section.login")).toBeNull();
  });
});

describe("mountApp", () => {
  test("is a no-op when the root is null", () => {
    expect(() => mountApp(null, newStore())).not.toThrow();
  });

  test("renders login, then swaps to the console on sign-in", () => {
    stubEmptyTeams();
    const store = newStore();
    const root = document.createElement("div");
    mountApp(root, store);
    expect(root.querySelector("section.login")).not.toBeNull();

    store.signIn("alice", USER);
    expect(root.querySelector("main.app")).not.toBeNull();
    expect(root.querySelector("section.login")).toBeNull();

    store.signOut();
    expect(root.querySelector("section.login")).not.toBeNull();
    expect(root.querySelector("main.app")).toBeNull();
  });

  test("constructs a default session store when none is given", () => {
    const root = document.createElement("div");
    expect(() => mountApp(root)).not.toThrow();
    // Default store is signed out, so the login screen renders.
    expect(root.querySelector("section.login")).not.toBeNull();
  });
});
