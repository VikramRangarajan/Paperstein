import { describe, expect, test } from "bun:test";
import type { CurrentUserResponse } from "../api/types.ts";
import { SessionStore } from "./session.ts";

/** An in-memory Storage stand-in so tests never touch real localStorage. */
class FakeStorage implements Storage {
  private readonly map = new Map<string, string>();
  get length(): number {
    return this.map.size;
  }
  clear(): void {
    this.map.clear();
  }
  getItem(key: string): string | null {
    return this.map.has(key) ? (this.map.get(key) as string) : null;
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

const USER: CurrentUserResponse = { id: "u1", name: "Ada", username: "alice" };

describe("SessionStore", () => {
  test("starts signed out with fresh storage", () => {
    const store = new SessionStore(new FakeStorage());
    expect(store.accessToken).toBe("");
    expect(store.currentUser).toBeNull();
    expect(store.isSignedIn).toBe(false);
  });

  test("restores a persisted token (still signed out until validated)", () => {
    const storage = new FakeStorage();
    storage.setItem("paperstein.token", "jwt-abc");
    const store = new SessionStore(storage);
    expect(store.accessToken).toBe("jwt-abc");
    expect(store.isSignedIn).toBe(false);
  });

  test("signIn records the token and user, persists the token, and notifies", () => {
    const storage = new FakeStorage();
    const store = new SessionStore(storage);
    const seen: Array<CurrentUserResponse | null> = [];
    store.subscribe((user) => seen.push(user));

    store.signIn("jwt-abc", USER);

    expect(store.isSignedIn).toBe(true);
    expect(store.currentUser).toEqual(USER);
    expect(store.accessToken).toBe("jwt-abc");
    expect(storage.getItem("paperstein.token")).toBe("jwt-abc");
    expect(seen).toEqual([USER]);
  });

  test("signOut clears the user and the stored token and notifies", () => {
    const storage = new FakeStorage();
    const store = new SessionStore(storage);
    store.signIn("jwt-abc", USER);
    const seen: Array<CurrentUserResponse | null> = [];
    store.subscribe((user) => seen.push(user));

    store.signOut();

    expect(store.isSignedIn).toBe(false);
    expect(store.currentUser).toBeNull();
    expect(store.accessToken).toBe("");
    expect(storage.getItem("paperstein.token")).toBeNull();
    expect(seen).toEqual([null]);
  });

  test("unsubscribe stops further notifications", () => {
    const store = new SessionStore(new FakeStorage());
    const seen: Array<CurrentUserResponse | null> = [];
    const unsubscribe = store.subscribe((user) => seen.push(user));

    store.signIn("jwt-abc", USER);
    unsubscribe();
    store.signOut();

    expect(seen).toEqual([USER]);
  });

  test("tracks restoring, restore failure, retry and expiry", () => {
    const storage = new FakeStorage();
    storage.setItem("paperstein.token", "jwt-abc");
    const store = new SessionStore(storage);
    expect(store.isRestoring).toBe(true);
    const failure = new Error("down");
    store.failRestore(failure);
    expect(store.isRestoring).toBe(false);
    expect(store.restoreError).toBe(failure);
    store.retryRestore();
    expect(store.isRestoring).toBe(true);
    expect(store.restoreError).toBeNull();
    store.expire();
    expect(store.notice).toContain("session expired");
    expect(store.isRestoring).toBe(false);
    store.signIn("t", USER);
    expect(store.notice).toBeNull();
  });

  test("works without any storage backend", () => {
    const store = new SessionStore(undefined);
    expect(store.accessToken).toBe("");
    store.signIn("jwt", { ...USER, username: "carol" });
    expect(store.isSignedIn).toBe(true);
    store.signOut();
    expect(store.isSignedIn).toBe(false);
  });
});
