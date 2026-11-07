import { describe, expect, test } from "bun:test";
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

describe("SessionStore", () => {
  test("starts empty with fresh storage", () => {
    const store = new SessionStore(new FakeStorage());
    expect(store.authReference).toBe("");
  });

  test("restores a persisted reference from storage", () => {
    const storage = new FakeStorage();
    storage.setItem("paperstein.authReference", "alice");
    expect(new SessionStore(storage).authReference).toBe("alice");
  });

  test("setAuthReference persists and notifies subscribers", () => {
    const storage = new FakeStorage();
    const store = new SessionStore(storage);
    const seen: string[] = [];
    store.subscribe((reference) => seen.push(reference));

    store.setAuthReference("bob");

    expect(store.authReference).toBe("bob");
    expect(storage.getItem("paperstein.authReference")).toBe("bob");
    expect(seen).toEqual(["bob"]);
  });

  test("unsubscribe stops further notifications", () => {
    const store = new SessionStore(new FakeStorage());
    const seen: string[] = [];
    const unsubscribe = store.subscribe((reference) => seen.push(reference));

    store.setAuthReference("a");
    unsubscribe();
    store.setAuthReference("b");

    expect(seen).toEqual(["a"]);
  });

  test("works without any storage backend", () => {
    const store = new SessionStore(undefined);
    expect(store.authReference).toBe("");
    store.setAuthReference("carol");
    expect(store.authReference).toBe("carol");
  });
});
