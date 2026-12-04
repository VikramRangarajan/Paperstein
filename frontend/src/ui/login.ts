/**
 * The signed-out pages: `/login` and `/signup`.
 *
 * Login (`POST /api/sessions`) returns a bearer token stored in the session;
 * sign-up (`POST /api/users`) creates the account then logs in. Both navigate
 * to `/` (the home feed) on success. Errors are shown inline. Each page links
 * to the other.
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

/** Sign up, then log in with the same credentials, then go home. */
export async function doSignUp(
  session: SessionStore,
  name: string,
  username: string,
  password: string,
  status: HTMLElement,
  onSuccess: () => void,
): Promise<void> {
  await runMutation(
    status,
    async () => {
      await api.signUp({ name, username, password });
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
      el("p", { class: "hint" }, ["Seeded users: alice, bob, carol (password: paperstein)."]),
      username.row,
      password.row,
      button,
      status,
      el("p", {}, ["No account? ", link("/signup", "Sign up")]),
    ]),
  ]);
}

/** Build the `/signup` page. */
export function buildSignUpPage(session: SessionStore, goHome: () => void): HTMLElement {
  const status = el("div", { class: "output" });
  const name = field("Display name", "Ada Lovelace");
  const username = field("Username", "ada");
  const password = field("Password (min 8 chars)", "");
  password.input.type = "password";

  const button = el("button", { type: "button" }, ["Sign up"]);
  button.addEventListener("click", () => {
    void doSignUp(
      session,
      name.input.value,
      username.input.value,
      password.input.value,
      status,
      goHome,
    );
  });

  return el("main", { class: "auth-page" }, [
    el("h1", { class: "brand" }, ["Paperstein 🧟"]),
    el("p", { class: "tagline" }, ["Bring dead research code back to life."]),
    el("section", { class: "card" }, [
      el("h2", {}, ["Sign up"]),
      name.row,
      username.row,
      password.row,
      button,
      status,
      el("p", {}, ["Already have an account? ", link("/login", "Log in")]),
    ]),
  ]);
}
