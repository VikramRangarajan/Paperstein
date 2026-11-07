/**
 * Top-level view: swap between the login screen and the signed-in console.
 *
 * The {@link SessionStore} is the single source of truth for who is signed in.
 * {@link mountApp} renders the right view for the current state, re-renders on
 * sign-in/out, and — when a token was persisted from a previous visit —
 * validates it against `GET /api/me` so a reload lands straight in the console
 * (or back on login if the token has expired).
 */

import { api } from "../api/client.ts";
import { buildConsole } from "./console.ts";
import { clear } from "./dom.ts";
import { buildLogin } from "./login.ts";
import { SessionStore } from "./session.ts";

/** Render either the console (when signed in) or the login screen. */
export function render(root: HTMLElement, session: SessionStore): void {
  clear(root);
  const user = session.currentUser;
  root.append(user ? buildConsole(session, user) : buildLogin(session));
}

/**
 * Validate a persisted token and sign the session in if it still resolves.
 *
 * Called once at mount when a token was restored from storage but no user is
 * resolved yet. A valid token signs the session in (which triggers a re-render
 * to the console); an expired/invalid one is cleared so the login screen shows.
 * Exported so tests can drive the restore path.
 */
export async function restoreSession(session: SessionStore): Promise<void> {
  const token = session.accessToken;
  if (!token || session.isSignedIn) {
    return;
  }
  try {
    const user = await api.me(token);
    session.signIn(token, user);
  } catch {
    session.signOut();
  }
}

/**
 * Mount the app into `root` and keep it in sync with the session.
 *
 * No-op when `root` is missing. Renders the current state, subscribes so a
 * sign-in/out re-renders the whole view, and kicks off a token restore when one
 * was persisted. Returns the restore promise so tests can await it; in the
 * browser it runs in the background.
 */
export function mountApp(
  root: HTMLElement | null,
  session: SessionStore = new SessionStore(),
): Promise<void> {
  if (!root) {
    return Promise.resolve();
  }
  render(root, session);
  session.subscribe(() => render(root, session));
  return restoreSession(session);
}
