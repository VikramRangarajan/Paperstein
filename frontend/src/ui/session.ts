/**
 * Holds the current demo identity: the signed-in user and the `X-Auth-Reference`
 * the UI sends.
 *
 * There is no real auth yet — the backend resolves the header to a seeded User,
 * and there is no sign-up endpoint. So "login" is: send a reference, and if
 * `GET /api/me` resolves it, remember that reference and the resolved user. The
 * reference is persisted to `localStorage` so a reload stays signed in;
 * subscribers re-render on sign-in and sign-out.
 */

import type { CurrentUserResponse } from "../api/types.ts";

const STORAGE_KEY = "paperstein.authReference";

export class SessionStore {
  private reference: string;
  private user: CurrentUserResponse | null = null;
  private readonly listeners = new Set<(user: CurrentUserResponse | null) => void>();
  private readonly storage: Storage | undefined;

  constructor(storage: Storage | undefined = globalThis.localStorage) {
    this.storage = storage;
    this.reference = storage?.getItem(STORAGE_KEY) ?? "";
  }

  /** The reference last used to sign in (may be set before validation). */
  get authReference(): string {
    return this.reference;
  }

  /** The resolved signed-in user, or null when signed out. */
  get currentUser(): CurrentUserResponse | null {
    return this.user;
  }

  /** True once a user has been resolved via `GET /api/me`. */
  get isSignedIn(): boolean {
    return this.user !== null;
  }

  /** Record a successful sign-in: the validated reference and its user. */
  signIn(reference: string, user: CurrentUserResponse): void {
    this.reference = reference;
    this.user = user;
    this.storage?.setItem(STORAGE_KEY, reference);
    this.notify();
  }

  /** Clear the signed-in user (keeps nothing; forgets the reference). */
  signOut(): void {
    this.reference = "";
    this.user = null;
    this.storage?.removeItem(STORAGE_KEY);
    this.notify();
  }

  /** Subscribe to sign-in/out changes; returns an unsubscribe function. */
  subscribe(listener: (user: CurrentUserResponse | null) => void): () => void {
    this.listeners.add(listener);
    return () => {
      this.listeners.delete(listener);
    };
  }

  private notify(): void {
    for (const listener of this.listeners) {
      listener(this.user);
    }
  }
}
