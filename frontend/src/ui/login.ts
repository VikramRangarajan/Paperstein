/**
 * The login view: resolve an `X-Auth-Reference` into a signed-in user.
 *
 * There is no sign-up and no password — the backend only recognizes seeded
 * references. So login offers one-click buttons for the seeded demo users plus
 * a free-text field for any reference, and validates the choice with
 * `GET /api/me`. A reference the backend rejects (401) shows an inline error
 * instead of letting every later call fail. On success the {@link SessionStore}
 * records the user and the app swaps to the console.
 */

import { api } from "../api/client.ts";
import { clear, el } from "./dom.ts";
import { errorMessage } from "./panel.ts";
import type { SessionStore } from "./session.ts";

/** Seeded demo users (auth reference → display name) for one-click sign-in. */
export const SEEDED_USERS: ReadonlyArray<{ reference: string; name: string }> = [
  { reference: "alice", name: "Alice Chen (Vision leader, NLP member)" },
  { reference: "bob", name: "Bob Okafor (Vision member)" },
  { reference: "carol", name: "Carol Diaz (NLP leader)" },
  { reference: "dave", name: "Dave Kim (no team)" },
];

/**
 * Validate `reference` via `GET /api/me` and sign in on success.
 *
 * Writes an error line into `status` when the reference is blank or rejected.
 * Exported so tests can drive the sign-in path directly.
 */
export async function attemptSignIn(
  session: SessionStore,
  reference: string,
  status: HTMLElement,
): Promise<void> {
  const trimmed = reference.trim();
  clear(status);
  if (trimmed.length === 0) {
    status.append(el("p", { class: "error" }, ["Enter or pick an auth reference."]));
    return;
  }
  try {
    const user = await api.me(trimmed);
    session.signIn(trimmed, user);
  } catch (error) {
    status.append(el("p", { class: "error" }, [`Sign-in failed. ${errorMessage(error)}`]));
  }
}

/** Build the login screen into a section element. */
export function buildLogin(session: SessionStore): HTMLElement {
  const status = el("div", { class: "output" });

  const input = el("input", { type: "text", placeholder: "auth reference" });
  const signInButton = el("button", { type: "button" }, ["Sign in"]);
  signInButton.addEventListener("click", () => {
    void attemptSignIn(session, input.value, status);
  });

  const seededButtons = SEEDED_USERS.map((user) => {
    const button = el("button", { type: "button", class: "seeded" }, [user.name]);
    button.addEventListener("click", () => {
      void attemptSignIn(session, user.reference, status);
    });
    return button;
  });

  return el("section", { class: "panel login" }, [
    el("h2", {}, ["Sign in"]),
    el("p", {}, ["Pick a seeded user, or enter any auth reference:"]),
    el("div", { class: "seeded-users" }, seededButtons),
    el("label", { class: "field" }, [el("span", {}, ["Auth reference"]), input]),
    signInButton,
    status,
  ]);
}
