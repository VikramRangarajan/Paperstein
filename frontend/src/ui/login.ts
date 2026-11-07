/**
 * The signed-out view: log in with a username/password, or sign up.
 *
 * Login (`POST /api/sessions`) returns a bearer token, which is stored in the
 * {@link SessionStore} along with the user. Sign-up (`POST /api/users`) creates
 * an account and then logs in with the same credentials, so a new user lands
 * straight in the console. Backend errors (wrong password, taken username, weak
 * password) are shown inline.
 */

import { api } from "../api/client.ts";
import { clear, el } from "./dom.ts";
import { field } from "./field.ts";
import { errorMessage } from "./panel.ts";
import type { SessionStore } from "./session.ts";

/**
 * Log in with `username`/`password`, signing the session in on success.
 *
 * Exported so tests can drive the login path directly. Writes an error line to
 * `status` on failure and leaves the session signed out.
 */
export async function attemptLogin(
  session: SessionStore,
  username: string,
  password: string,
  status: HTMLElement,
): Promise<void> {
  clear(status);
  try {
    const result = await api.login({ username, password });
    session.signIn(result.access_token, result.user);
  } catch (error) {
    status.append(el("p", { class: "error" }, [`Login failed. ${errorMessage(error)}`]));
  }
}

/**
 * Sign up, then log in with the same credentials.
 *
 * On a successful `POST /api/users` the account exists but the client has no
 * token yet, so this immediately logs in. Any error (taken username, weak
 * password) is shown inline and the session stays signed out.
 */
export async function attemptSignUp(
  session: SessionStore,
  name: string,
  username: string,
  password: string,
  status: HTMLElement,
): Promise<void> {
  clear(status);
  try {
    await api.signUp({ name, username, password });
    await attemptLogin(session, username, password, status);
  } catch (error) {
    status.append(el("p", { class: "error" }, [`Sign-up failed. ${errorMessage(error)}`]));
  }
}

/** Build the login form (username + password). */
function loginForm(session: SessionStore, status: HTMLElement): HTMLElement {
  const username = field("Username", "alice");
  const password = field("Password", "");
  password.input.type = "password";

  const button = el("button", { type: "button" }, ["Log in"]);
  button.addEventListener("click", () => {
    void attemptLogin(session, username.input.value, password.input.value, status);
  });

  return el("section", { class: "panel" }, [
    el("h2", {}, ["Log in"]),
    el("p", {}, ["Seeded users: alice, bob, carol, dave (password: paperstein)."]),
    username.row,
    password.row,
    button,
  ]);
}

/** Build the sign-up form (name + username + password). */
function signUpForm(session: SessionStore, status: HTMLElement): HTMLElement {
  const name = field("Display name", "Ada Lovelace");
  const username = field("Username", "ada");
  const password = field("Password (min 8 chars)", "");
  password.input.type = "password";

  const button = el("button", { type: "button" }, ["Sign up"]);
  button.addEventListener("click", () => {
    void attemptSignUp(
      session,
      name.input.value,
      username.input.value,
      password.input.value,
      status,
    );
  });

  return el("section", { class: "panel" }, [
    el("h2", {}, ["Sign up"]),
    name.row,
    username.row,
    password.row,
    button,
  ]);
}

/** Build the whole signed-out screen: login and sign-up, sharing a status area. */
export function buildLogin(session: SessionStore): HTMLElement {
  const status = el("div", { class: "output" });
  return el("main", { class: "app login" }, [
    el("header", { class: "identity" }, [el("strong", {}, ["Paperstein"])]),
    loginForm(session, status),
    signUpForm(session, status),
    status,
  ]);
}
