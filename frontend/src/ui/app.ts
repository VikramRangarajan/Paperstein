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

import { ApiError, api, setUnauthorizedHandler } from "../api/client.ts";
import { buildSubmissionsNotice, loadAppConfig } from "./config.ts";
import { clear, el, link } from "./dom.ts";
import { buildLoginPage, buildSignUpPage } from "./login.ts";
import { buildAccountPage } from "./pages/account.ts";
import { buildFeedPage } from "./pages/feed.ts";
import { buildKnowledgePage } from "./pages/knowledge.ts";
import { buildKnowledgeIndexPage } from "./pages/knowledge_index.ts";
import { buildProjectDetailPage } from "./pages/project_detail.ts";
import { buildProjectsPage } from "./pages/projects.ts";
import { buildTeamDetailPage } from "./pages/team_detail.ts";
import { Router } from "./router.ts";
import { SessionStore } from "./session.ts";
import { buildShell } from "./shell.ts";
import { NOT_FOUND_MESSAGE, setTitle, showError } from "./view.ts";

/** Build a router with every app route registered. */
export function buildRouter(): Router {
  return new Router()
    .add("/login")
    .add("/signup")
    .add("/")
    .add("/projects")
    .add("/projects/:id")
    .add("/knowledge")
    .add("/account")
    .add("/teams/:id")
    .add("/teams/:id/knowledge");
}

/** Document title (before the app name) for each route pattern. */
const ROUTE_TITLES: Record<string, string> = {
  "/login": "Log in",
  "/signup": "Sign up",
  "/": "Public projects",
  "/projects": "Projects",
  "/projects/:id": "Project",
  "/knowledge": "Knowledge base",
  "/account": "Account",
  "/teams/:id": "Team",
  "/teams/:id/knowledge": "Knowledge base",
};

/** The last path rendered into each root, to detect real navigations. */
const renderedPaths = new WeakMap<HTMLElement, string>();

/**
 * After a render: set the title and, when the path changed, scroll to the top
 * and move focus to the page heading so keyboard/screen-reader users land at
 * the start of the new page.
 */
function finishRender(root: HTMLElement, path: string, title: string | undefined): void {
  setTitle(title);
  if (renderedPaths.get(root) === path) {
    return;
  }
  renderedPaths.set(root, path);
  globalThis.scrollTo?.(0, 0);
  const heading = root.querySelector("h1");
  if (heading) {
    heading.setAttribute("tabindex", "-1");
    heading.focus({ preventScroll: true });
  }
}

/** A minimal screen shown while a stored session is being validated. */
function buildLoadingScreen(): HTMLElement {
  return el("main", { class: "auth-page" }, [
    el("h1", { class: "visually-hidden" }, ["Paperstein"]),
    el("p", { class: "status", "aria-live": "polite" }, ["Loading…"]),
  ]);
}

/** The screen shown when the stored session could not be checked (server down). */
function buildRestoreFailedScreen(session: SessionStore): HTMLElement {
  const retry = el("button", { type: "button" }, ["Try again"]);
  retry.addEventListener("click", () => {
    session.retryRestore();
    void restoreSession(session);
  });
  const logOut = el("button", { type: "button", class: "small" }, ["Log out"]);
  logOut.addEventListener("click", () => session.signOut());
  const message = el("div", {});
  showError(message, session.restoreError);
  return el("main", { class: "auth-page" }, [
    el("h1", {}, ["Paperstein 🧟"]),
    message,
    el("p", {}, [retry, " ", logOut]),
  ]);
}

/** The logged-in "not found" page, with a way back. */
function buildNotFoundPage(): HTMLElement {
  return el("section", { class: "page" }, [
    el("h1", {}, ["Not found"]),
    el("p", {}, [NOT_FOUND_MESSAGE]),
    el("p", {}, [link("/", "Back to Home")]),
  ]);
}

/**
 * Render the view for the current route and auth state into `root`.
 *
 * Signed-out: only `/login` and `/signup` render their pages. A protected path
 * is remembered in `session.returnTo` (so login returns there) and the URL is
 * swapped to `/login`; an unknown path just goes to `/login`. While a stored
 * token is being validated a loading screen shows instead of the login form.
 * Signed-in: the matched page is wrapped in the shell; `/login` and `/signup`
 * redirect to the remembered path or `/`; an unknown path shows a not-found
 * page with a link home.
 */
export function renderRoute(root: HTMLElement, session: SessionStore, router: Router): void {
  const navigate = (path: string) => router.navigate(path);
  const replace = (path: string) => router.replace(path);
  const path = router.currentPath();
  const match = router.resolve(path);
  clear(root);
  const notice = buildSubmissionsNotice();
  if (notice !== null) {
    root.append(notice);
  }

  const user = session.currentUser;
  if (user === null) {
    if (session.isRestoring) {
      setTitle("Loading");
      root.append(buildLoadingScreen());
      return;
    }
    if (session.restoreError !== null) {
      setTitle();
      root.append(buildRestoreFailedScreen(session));
      return;
    }
    if (match?.pattern === "/signup") {
      root.append(buildSignUpPage());
      finishRender(root, path, ROUTE_TITLES["/signup"]);
      return;
    }
    if (match !== null && match.pattern !== "/login") {
      session.returnTo = path;
    }
    if (path !== "/login") {
      router.replace("/login", false);
    }
    const login = buildLoginPage(session, () => undefined);
    if (session.notice !== null) {
      const notice = el("p", { class: "error", role: "alert" }, [session.notice]);
      login.querySelector(".card h2")?.after(notice);
    }
    root.append(login);
    finishRender(root, "/login", ROUTE_TITLES["/login"]);
    return;
  }

  if (match?.pattern === "/login" || match?.pattern === "/signup") {
    const target = session.returnTo ?? "/";
    session.returnTo = null;
    router.replace(target);
    return;
  }
  const onSignOut = () => {
    session.signOut();
    session.returnTo = null;
  };
  if (match === null) {
    root.append(buildShell(user, path, buildNotFoundPage(), onSignOut));
    finishRender(root, path, "Not found");
    return;
  }

  const page = buildPage(session, match.pattern, match.params, navigate, replace);
  root.append(buildShell(user, path, page, onSignOut));
  finishRender(root, path, ROUTE_TITLES[match.pattern]);
}

/** Build the page element for a matched signed-in route. */
function buildPage(
  session: SessionStore,
  pattern: string,
  params: Record<string, string>,
  navigate: (path: string) => void,
  replace: (path: string) => void,
): HTMLElement {
  switch (pattern) {
    case "/projects":
      return buildProjectsPage(session);
    case "/projects/:id":
      return buildProjectDetailPage(session, params.id, navigate);
    case "/knowledge":
      return buildKnowledgeIndexPage(session, replace);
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
  } catch (error) {
    if (error instanceof ApiError && error.status === 401) {
      // Only an explicit rejection means the token is bad; keep it otherwise.
      if (session.accessToken === token) {
        session.signOut();
      }
    } else {
      session.failRestore(error);
    }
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
  setUnauthorizedHandler(() => {
    // A signed-out session has no token, so a late 401 from an old request is ignored.
    if (session.accessToken) {
      session.expire();
    }
  });
  router.start(render);
  session.subscribe(render);
  render();
  void loadAppConfig().then((changed) => {
    if (changed) {
      render();
    }
  });
  return restoreSession(session);
}
