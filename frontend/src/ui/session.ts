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

/** Shown on the login page after the server rejects the session. */
export const SESSION_EXPIRED_MESSAGE = "Your session expired. Please log in again.";

/** The slice of `Storage` the session uses — just token persistence. */
export interface TokenStorage {
  getItem(key: string): string | null;
  setItem(key: string, value: string): void;
  removeItem(key: string): void;
}

export class SessionStore {
  private token: string;
  private user: CurrentUserResponse | null = null;
  private restoreFailure: unknown = null;
  /** A one-shot message for the login page (e.g. "session expired"). */
  notice: string | null = null;
  /** Where to send the user after the next successful login. */
  returnTo: string | null = null;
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

  /** True while a stored token is still being validated (no user, no failure). */
  get isRestoring(): boolean {
    return this.token !== "" && this.user === null && this.restoreFailure === null;
  }

  /** The error from the last failed restore (network/5xx), or null. */
  get restoreError(): unknown {
    return this.restoreFailure;
  }

  /** Record that validating the stored token failed without a 401. */
  failRestore(error: unknown): void {
    this.restoreFailure = error;
    this.notify();
  }

  /** Forget a previous restore failure so the next attempt shows loading. */
  retryRestore(): void {
    this.restoreFailure = null;
    this.notify();
  }

  /** Sign out because the server rejected the token mid-session. */
  expire(): void {
    this.notice = SESSION_EXPIRED_MESSAGE;
    this.signOut();
  }

  /** Record a successful sign-in: the token and its resolved user. */
  signIn(token: string, user: CurrentUserResponse): void {
    this.token = token;
    this.user = user;
    this.notice = null;
    this.restoreFailure = null;
    this.storage?.setItem(TOKEN_KEY, token);
    this.notify();
  }

  /** Replace the resolved user without notifying subscribers (no re-render). */
  updateUser(user: CurrentUserResponse): void {
    this.user = user;
  }

  /** Clear the session (forgets the token and user). */
  signOut(): void {
    this.token = "";
    this.user = null;
    this.restoreFailure = null;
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
