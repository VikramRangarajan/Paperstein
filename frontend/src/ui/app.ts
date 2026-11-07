/**
 * Top-level view: swap between the login screen and the signed-in console.
 *
 * The {@link SessionStore} is the single source of truth for who is signed in.
 * {@link mountApp} renders the right view for the current state and re-renders
 * whenever sign-in/out happens, so logging in replaces the login screen with
 * the console and logging out does the reverse.
 */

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
 * Mount the app into `root` and keep it in sync with the session.
 *
 * No-op when `root` is missing. Subscribes to the session so a sign-in or
 * sign-out re-renders the whole view; returns nothing (the subscription lives
 * for the page's lifetime, which is the intended behavior for the SPA root).
 */
export function mountApp(
  root: HTMLElement | null,
  session: SessionStore = new SessionStore(),
): void {
  if (!root) {
    return;
  }
  render(root, session);
  session.subscribe(() => render(root, session));
}
