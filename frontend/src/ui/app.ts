/**
 * The application root: owns the {@link Router} and {@link SessionStore}, maps
 * routes to pages, and renders the right thing for the current URL and auth
 * state.
 *
 * Auth routing: `/login` and `/signup` are the signed-out pages. Every other
 * route requires a signed-in session; when signed out, the app shows the login
 * page (and the router stays on `/login`). On load, a persisted token is
 * validated via `GET /api/me` so a reload lands back where it belongs.
 *
 * Security: the token lives only in the session store and is sent solely as the
 * `Authorization` header to same-origin `/api`. Pages build DOM via `el`/
 * `textContent`, so URL params and server strings are never interpreted as HTML.
 */

import { api } from "../api/client.ts";
import { buildDowntimeBanner } from "./banner.ts";
import { clear, el } from "./dom.ts";
import { buildLoginPage, buildSignUpPage } from "./login.ts";
import { buildAccountPage } from "./pages/account.ts";
import { buildFeedPage } from "./pages/feed.ts";
import { buildKnowledgePage } from "./pages/knowledge.ts";
import { buildProjectDetailPage } from "./pages/project_detail.ts";
import { buildProjectsPage } from "./pages/projects.ts";
import { buildTeamDetailPage } from "./pages/team_detail.ts";
import { Router } from "./router.ts";
import { SessionStore } from "./session.ts";
import { buildShell } from "./shell.ts";

/** Build a router with every app route registered. */
export function buildRouter(): Router {
  return new Router()
    .add("/login")
    .add("/signup")
    .add("/")
    .add("/projects")
    .add("/projects/:id")
    .add("/account")
    .add("/teams/:id")
    .add("/teams/:id/knowledge");
}

/**
 * Render the view for the current route and auth state into `root`.
 *
 * Signed-out: only `/login` and `/signup` render their pages; any other path
 * falls back to the login page. Signed-in: the matched page is wrapped in the
 * shell; `/login` and `/signup` redirect to `/`. An unknown path shows a simple
 * not-found inside the shell.
 */
export function renderRoute(root: HTMLElement, session: SessionStore, router: Router): void {
  const navigate = (path: string) => router.navigate(path);
  const path = router.currentPath();
  const match = router.resolve(path);
  clear(root);
  root.append(buildDowntimeBanner());

  const user = session.currentUser;
  if (user === null) {
    if (match?.pattern === "/signup") {
      root.append(buildSignUpPage(session, () => navigate("/")));
    } else {
      root.append(buildLoginPage(session, () => navigate("/")));
    }
    return;
  }

  if (match?.pattern === "/login" || match?.pattern === "/signup") {
    navigate("/");
    return;
  }
  if (match === null) {
    const notFound = el("section", { class: "page" }, [el("h1", {}, ["Not found"])]);
    root.append(buildShell(user, path, notFound, () => session.signOut()));
    return;
  }

  const page = buildPage(session, match.pattern, match.params, navigate);
  root.append(buildShell(user, path, page, () => session.signOut()));
}

/** Build the page element for a matched signed-in route. */
function buildPage(
  session: SessionStore,
  pattern: string,
  params: Record<string, string>,
  navigate: (path: string) => void,
): HTMLElement {
  switch (pattern) {
    case "/projects":
      return buildProjectsPage(session);
    case "/projects/:id":
      return buildProjectDetailPage(session, params.id, navigate);
    case "/account":
      return buildAccountPage(session, navigate);
    case "/teams/:id":
      return buildTeamDetailPage(session, params.id, navigate);
    case "/teams/:id/knowledge":
      return buildKnowledgePage(session, params.id);
    default:
      return buildFeedPage(session);
  }
}

/**
 * Validate a persisted token so a reload restores the session.
 *
 * When a token was stored but no user is resolved, confirm it via `GET /api/me`
 * and sign in; a failure clears it. Exported for tests.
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
 * Mount the app into `root`: wire the router, re-render on navigation and on
 * sign-in/out, restore any persisted session, and render the initial route.
 *
 * Returns the restore promise so tests can await it. No-op when `root` is null.
 */
export function mountApp(
  root: HTMLElement | null,
  session: SessionStore = new SessionStore(),
  router: Router = buildRouter(),
): Promise<void> {
  if (!root) {
    return Promise.resolve();
  }
  const render = () => renderRoute(root, session, router);
  router.start(render);
  session.subscribe(render);
  render();
  return restoreSession(session);
}
