/**
 * Shared test helpers for the UI: an in-memory Storage, a route-stubbing fetch,
 * and a signed-in session factory. Not a test file itself (no `.test` suffix),
 * so the coverage preloader imports it; its helpers are exercised by the tests
 * that import them.
 */

import type { CurrentUserResponse } from "../api/types.ts";
import { SessionStore, type TokenStorage } from "./session.ts";

export const TEST_USER: CurrentUserResponse = { id: "u", name: "Alice Chen", username: "alice" };

/** A minimal in-memory TokenStorage so SessionStore never touches localStorage. */
export class FakeStorage implements TokenStorage {
  private readonly map: Map<string, string>;
  constructor() {
    this.map = new Map();
  }
  getItem(key: string): string | null {
    return this.map.get(key) ?? null;
  }
  removeItem(key: string): void {
    this.map.delete(key);
  }
  setItem(key: string, value: string): void {
    this.map.set(key, value);
  }
}

export type StubReply = { status: number; body: unknown };
export type StubRoute = (init: RequestInit) => StubReply;

/**
 * Install a fetch stub that routes by `METHOD /api/path` and records calls.
 *
 * An unmatched route replies 404 so a missing stub is obvious. Returns the
 * recorded calls for assertions.
 */
export function stubRoutes(routes: Record<string, StubRoute>): {
  calls: Array<[string, RequestInit]>;
} {
  const calls: Array<[string, RequestInit]> = [];
  globalThis.fetch = ((url: string, init: RequestInit) => {
    calls.push([url, init]);
    const handler = routes[`${init.method ?? "GET"} ${url}`];
    const { status, body } = handler
      ? handler(init)
      : { status: 404, body: { detail: `no stub for ${init.method ?? "GET"} ${url}` } };
    return Promise.resolve(
      new Response(JSON.stringify(body), {
        status,
        headers: { "Content-Type": "application/json" },
      }),
    );
  }) as unknown as typeof fetch;
  return { calls };
}

/** A signed-in session over fresh in-memory storage. */
export function signedInStore(): SessionStore {
  const store = new SessionStore(new FakeStorage());
  store.signIn("jwt-test", TEST_USER);
  return store;
}

/** A signed-out session over fresh in-memory storage. */
export function signedOutStore(): SessionStore {
  return new SessionStore(new FakeStorage());
}

/** Let queued microtasks/macrotasks settle (async loads render). */
export async function settle(): Promise<void> {
  await new Promise((resolve) => setTimeout(resolve, 0));
  await new Promise((resolve) => setTimeout(resolve, 0));
}

/** Submit the form that contains `control` (what Enter or a submit click does). */
export function submitFormOf(control: Element | null | undefined): void {
  control?.closest("form")?.dispatchEvent(new Event("submit", { cancelable: true }));
}
