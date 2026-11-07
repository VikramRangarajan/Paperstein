/**
 * Holds the current session: the signed-in user and their bearer token.
 *
 * Login (`POST /api/sessions`) returns a JWT the UI sends as
 * `Authorization: Bearer <token>` on every authenticated request. The token is
 * persisted to `localStorage` so a reload stays signed in; subscribers
 * re-render on sign-in and sign-out.
 */

import type { CurrentUserResponse } from "../api/types.ts";

const TOKEN_KEY = "paperstein.token";

/** The slice of `Storage` the session uses — just token persistence. */
export interface TokenStorage {
  getItem(key: string): string | null;
  setItem(key: string, value: string): void;
  removeItem(key: string): void;
}

export class SessionStore {
  private token: string;
  private user: CurrentUserResponse | null = null;
  private readonly listeners = new Set<(user: CurrentUserResponse | null) => void>();
  private readonly storage: TokenStorage | undefined;

  constructor(storage: TokenStorage | undefined = globalThis.localStorage) {
    this.storage = storage;
    this.token = storage?.getItem(TOKEN_KEY) ?? "";
  }

  /** The persisted bearer token (may be set before the user is resolved). */
  get accessToken(): string {
    return this.token;
  }

  /** The resolved signed-in user, or null when signed out. */
  get currentUser(): CurrentUserResponse | null {
    return this.user;
  }

  /** True once a user has been resolved for the current token. */
  get isSignedIn(): boolean {
    return this.user !== null;
  }

  /** Record a successful sign-in: the token and its resolved user. */
  signIn(token: string, user: CurrentUserResponse): void {
    this.token = token;
    this.user = user;
    this.storage?.setItem(TOKEN_KEY, token);
    this.notify();
  }

  /** Clear the session (forgets the token and user). */
  signOut(): void {
    this.token = "";
    this.user = null;
    this.storage?.removeItem(TOKEN_KEY);
    this.notify();
  }

  /** Subscribe to sign-in/out changes; returns an unsubscribe function. */
  subscribe(listener: (user: CurrentUserResponse | null) => void): () => void {
    this.listeners.add(listener);
    return () => this.listeners.delete(listener);
  }

  private notify(): void {
    for (const listener of this.listeners) {
      listener(this.user);
    }
  }
}
