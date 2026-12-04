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
import { buildForm, field, trimmed } from "./field.ts";
import type { SessionStore } from "./session.ts";

/** Log in; on success store the session. Throws the API error on failure. */
export async function doLogin(
  session: SessionStore,
  username: string,
  password: string,
): Promise<void> {
  const result = await api.login({ username, password });
  session.signIn(result.access_token, result.user);
}

/** The steps Paperstein runs for a paper, shown to signed-out visitors. */
export const HOW_IT_WORKS: readonly string[] = [
  "Submit a paper and its GitHub repository.",
  "A Kiro agent reads the paper and forks the repo into the Paperstein GitHub organization.",
  "It fixes the code so it installs and runs, then runs the paper's experiments on a cluster.",
  "You get a branch with the fixes and a report of which results reproduced.",
];

/** A short "how it works" card for visitors who have not logged in yet. */
function buildHowItWorks(): HTMLElement {
  return el("section", { class: "card how-it-works" }, [
    el("h2", {}, ["How it works"]),
    el(
      "ol",
      {},
      HOW_IT_WORKS.map((step) => el("li", {}, [step])),
    ),
  ]);
}

/** Build the `/login` page. */
export function buildLoginPage(session: SessionStore, goHome: () => void): HTMLElement {
  const username = field("Username", "", "", { autocomplete: "username", required: true });
  const password = field("Password", "", "", {
    type: "password",
    autocomplete: "current-password",
    required: true,
  });
  const form = buildForm([username.row, password.row], {
    submitLabel: "Log in",
    onSubmit: async () => {
      await doLogin(session, trimmed(username.input), password.input.value);
      return undefined;
    },
    onDone: goHome,
  });

  return el("main", { class: "auth-page" }, [
    el("h1", { class: "brand" }, ["Paperstein 🧟"]),
    el("p", { class: "tagline" }, ["Bring dead research code back to life."]),
    el("section", { class: "card" }, [
      el("h2", {}, ["Log in"]),
      form,
      el("p", {}, ["No account? ", link("/signup", "Sign up")]),
    ]),
    buildHowItWorks(),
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
