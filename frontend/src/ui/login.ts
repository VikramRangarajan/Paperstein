/**
 * The signed-out pages: `/login` and `/signup`.
 *
 * Login (`POST /api/sessions`) returns a bearer token stored in the session and
 * navigates to `/` (the home feed) on success; errors are shown inline. Self-
 * service sign-up is disabled during judging, so `/signup` only explains that
 * and links back to login.
 */

import { api } from "../api/client.ts";
import { el, link } from "./dom.ts";
import { field } from "./field.ts";
import type { SessionStore } from "./session.ts";
import { runMutation } from "./view.ts";

/** Log in and, on success, store the session and go home. */
export async function doLogin(
  session: SessionStore,
  username: string,
  password: string,
  status: HTMLElement,
  onSuccess: () => void,
): Promise<void> {
  await runMutation(
    status,
    async () => {
      const result = await api.login({ username, password });
      session.signIn(result.access_token, result.user);
    },
    onSuccess,
  );
}

/** Build the `/login` page. */
export function buildLoginPage(session: SessionStore, goHome: () => void): HTMLElement {
  const status = el("div", { class: "output" });
  const username = field("Username", "alice");
  const password = field("Password", "");
  password.input.type = "password";

  const button = el("button", { type: "button" }, ["Log in"]);
  button.addEventListener("click", () => {
    void doLogin(session, username.input.value, password.input.value, status, goHome);
  });

  return el("main", { class: "auth-page" }, [
    el("h1", { class: "brand" }, ["Paperstein 🧟"]),
    el("p", { class: "tagline" }, ["Bring dead research code back to life."]),
    el("section", { class: "card" }, [
      el("h2", {}, ["Log in"]),
      username.row,
      password.row,
      button,
      status,
      el("p", {}, ["No account? ", link("/signup", "Sign up")]),
    ]),
  ]);
}

/** Message shown on `/signup` while account creation is closed. */
export const SIGNUP_DISABLED_MESSAGE =
  "Account creation is disabled during the Kiroween judging period.";

/** Build the `/signup` page: no form, just the notice and a link back to login. */
export function buildSignUpPage(): HTMLElement {
  return el("main", { class: "auth-page" }, [
    el("h1", { class: "brand" }, ["Paperstein 🧟"]),
    el("p", { class: "tagline" }, ["Bring dead research code back to life."]),
    el("section", { class: "card" }, [
      el("h2", {}, ["Sign up"]),
      el("p", { class: "hint" }, [SIGNUP_DISABLED_MESSAGE]),
      el("p", {}, [link("/login", "Back to log in")]),
    ]),
  ]);
}
