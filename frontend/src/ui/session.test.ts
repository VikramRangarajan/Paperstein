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

const USER: CurrentUserResponse = { id: "u1", name: "Ada", auth_reference: "alice" };

describe("SessionStore", () => {
  test("starts signed out with fresh storage", () => {
    const store = new SessionStore(new FakeStorage());
    expect(store.authReference).toBe("");
    expect(store.currentUser).toBeNull();
    expect(store.isSignedIn).toBe(false);
  });

  test("restores a persisted reference (still signed out until validated)", () => {
    const storage = new FakeStorage();
    storage.setItem("paperstein.authReference", "alice");
    const store = new SessionStore(storage);
    expect(store.authReference).toBe("alice");
    expect(store.isSignedIn).toBe(false);
  });

  test("signIn records the user, persists the reference, and notifies", () => {
    const storage = new FakeStorage();
    const store = new SessionStore(storage);
    const seen: Array<CurrentUserResponse | null> = [];
    store.subscribe((user) => seen.push(user));

    store.signIn("alice", USER);

    expect(store.isSignedIn).toBe(true);
    expect(store.currentUser).toEqual(USER);
    expect(store.authReference).toBe("alice");
    expect(storage.getItem("paperstein.authReference")).toBe("alice");
    expect(seen).toEqual([USER]);
  });

  test("signOut clears the user and the stored reference and notifies", () => {
    const storage = new FakeStorage();
    const store = new SessionStore(storage);
    store.signIn("alice", USER);
    const seen: Array<CurrentUserResponse | null> = [];
    store.subscribe((user) => seen.push(user));

    store.signOut();

    expect(store.isSignedIn).toBe(false);
    expect(store.currentUser).toBeNull();
    expect(store.authReference).toBe("");
    expect(storage.getItem("paperstein.authReference")).toBeNull();
    expect(seen).toEqual([null]);
  });

  test("unsubscribe stops further notifications", () => {
    const store = new SessionStore(new FakeStorage());
    const seen: Array<CurrentUserResponse | null> = [];
    const unsubscribe = store.subscribe((user) => seen.push(user));

    store.signIn("alice", USER);
    unsubscribe();
    store.signOut();

    expect(seen).toEqual([USER]);
  });

  test("works without any storage backend", () => {
    const store = new SessionStore(undefined);
    expect(store.authReference).toBe("");
    store.signIn("carol", { ...USER, auth_reference: "carol" });
    expect(store.isSignedIn).toBe(true);
    store.signOut();
    expect(store.isSignedIn).toBe(false);
  });
});
