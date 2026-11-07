import { afterEach, describe, expect, mock, test } from "bun:test";
import type { CurrentUserResponse } from "../api/types.ts";
import { attemptSignIn, buildLogin, SEEDED_USERS } from "./login.ts";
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

/** Stub fetch to resolve /me for known refs and 401 otherwise. */
function stubMe(known: Record<string, CurrentUserResponse>): void {
  globalThis.fetch = mock((_url: string, init: RequestInit) => {
    const headers = (init.headers ?? {}) as Record<string, string>;
    const ref = headers["X-Auth-Reference"];
    const user = known[ref];
    if (user) {
      return Promise.resolve(
        new Response(JSON.stringify(user), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        }),
      );
    }
    return Promise.resolve(
      new Response(JSON.stringify({ detail: "Unknown auth reference" }), {
        status: 401,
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

describe("attemptSignIn", () => {
  test("signs in when the reference resolves", async () => {
    const user: CurrentUserResponse = { id: "u", name: "Ada", auth_reference: "alice" };
    stubMe({ alice: user });
    const store = newStore();
    const status = document.createElement("div");

    await attemptSignIn(store, "alice", status);

    expect(store.isSignedIn).toBe(true);
    expect(store.currentUser).toEqual(user);
    expect(status.querySelector(".error")).toBeNull();
  });

  test("trims the reference before validating", async () => {
    const user: CurrentUserResponse = { id: "u", name: "Ada", auth_reference: "alice" };
    stubMe({ alice: user });
    const store = newStore();

    await attemptSignIn(store, "  alice  ", document.createElement("div"));

    expect(store.authReference).toBe("alice");
  });

  test("shows an error and stays signed out on a blank reference", async () => {
    stubMe({});
    const store = newStore();
    const status = document.createElement("div");

    await attemptSignIn(store, "   ", status);

    expect(store.isSignedIn).toBe(false);
    expect(status.querySelector(".error")?.textContent).toContain("Enter or pick");
  });

  test("shows an error and stays signed out when the backend rejects it", async () => {
    stubMe({});
    const store = newStore();
    const status = document.createElement("div");

    await attemptSignIn(store, "nobody", status);

    expect(store.isSignedIn).toBe(false);
    expect(status.querySelector(".error")?.textContent).toContain("Sign-in failed");
  });
});

describe("buildLogin", () => {
  test("renders a button per seeded user plus a reference field", () => {
    const login = buildLogin(newStore());
    const seeded = login.querySelectorAll("button.seeded");
    expect(seeded.length).toBe(SEEDED_USERS.length);
    expect(login.querySelector('input[type="text"]')).not.toBeNull();
  });

  test("clicking a seeded button signs in", async () => {
    const user: CurrentUserResponse = { id: "u", name: "Alice Chen", auth_reference: "alice" };
    stubMe({ alice: user });
    const store = newStore();
    const login = buildLogin(store);

    const aliceButton = [...login.querySelectorAll("button.seeded")].find((b) =>
      b.textContent?.startsWith("Alice"),
    );
    aliceButton?.dispatchEvent(new Event("click"));
    await new Promise((resolve) => setTimeout(resolve, 0));

    expect(store.currentUser).toEqual(user);
  });

  test("clicking Sign in with the typed reference signs in", async () => {
    const user: CurrentUserResponse = { id: "u", name: "Carol", auth_reference: "carol" };
    stubMe({ carol: user });
    const store = newStore();
    const login = buildLogin(store);

    const input = login.querySelector('input[type="text"]') as HTMLInputElement;
    input.value = "carol";
    const signIn = [...login.querySelectorAll("button")].find((b) => b.textContent === "Sign in");
    signIn?.dispatchEvent(new Event("click"));
    await new Promise((resolve) => setTimeout(resolve, 0));

    expect(store.currentUser).toEqual(user);
  });
});
