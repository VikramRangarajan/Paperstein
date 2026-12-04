import { afterEach, beforeEach, describe, expect, mock, test } from "bun:test";
import { buildRouter, mountApp, renderRoute, restoreSession } from "./app.ts";
import { setSubmissionsDisabledReason } from "./config.ts";
import type { Router } from "./router.ts";
import type { SessionStore } from "./session.ts";
import { SessionStore as Store } from "./session.ts";
import {
  FakeStorage,
  settle,
  signedInStore,
  signedOutStore,
  stubRoutes,
  submitFormOf,
  TEST_USER,
} from "./test_support.ts";

/** Stub routes used across most signed-in page renders. */
function stubCommon(extra: Record<string, () => { status: number; body: unknown }> = {}) {
  return stubRoutes({
    "GET /api/me": () => ({ status: 200, body: TEST_USER }),
    "GET /api/me/teams": () => ({ status: 200, body: [] }),
    "GET /api/me/projects": () => ({ status: 200, body: [] }),
    "GET /api/feed": () => ({ status: 200, body: [] }),
    ...extra,
  });
}

function routerAt(path: string): Router {
  globalThis.location.href = `http://localhost${path}`;
  return buildRouter();
}

beforeEach(() => {
  globalThis.location.href = "http://localhost/";
});

afterEach(() => {
  setSubmissionsDisabledReason(null);
  mock.restore();
  globalThis.location.href = "http://localhost/";
});

describe("renderRoute (signed out)", () => {
  test("shows the login page on /login", () => {
    const root = document.createElement("div");
    renderRoute(root, signedOutStore(), routerAt("/login"));
    expect(root.querySelector(".auth-page h2")?.textContent).toBe("Log in");
  });

  test("shows the notice once on the login and sign-up pages when submissions are off", () => {
    setSubmissionsDisabledReason("Closed.");
    for (const path of ["/login", "/signup"]) {
      const root = document.createElement("div");
      renderRoute(root, signedOutStore(), routerAt(path));
      const banners = root.querySelectorAll(".banner-warning");
      expect(banners.length).toBe(1);
      expect(banners[0]?.textContent).toContain("Closed.");
    }
  });

  test("shows no notice when submissions are on", () => {
    const root = document.createElement("div");
    renderRoute(root, signedOutStore(), routerAt("/login"));
    expect(root.querySelector(".banner-warning")).toBeNull();
  });

  test("shows the sign-up page on /signup", () => {
    const root = document.createElement("div");
    renderRoute(root, signedOutStore(), routerAt("/signup"));
    expect(root.querySelector(".auth-page h2")?.textContent).toBe("Sign up");
    expect(root.textContent).toContain("Account creation is disabled");
  });

  test("falls back to login for any other path when signed out", () => {
    const root = document.createElement("div");
    renderRoute(root, signedOutStore(), routerAt("/projects"));
    expect(root.querySelector(".auth-page h2")?.textContent).toBe("Log in");
  });
});

describe("renderRoute (signed in)", () => {
  test("renders the feed inside the shell on /", async () => {
    stubCommon();
    const root = document.createElement("div");
    renderRoute(root, signedInStore(), routerAt("/"));
    await settle();
    expect(root.querySelector(".layout")).not.toBeNull();
    expect(root.querySelector(".page h1")?.textContent).toBe("Public projects");
  });

  test("shows the notice once above the shell when submissions are off", async () => {
    setSubmissionsDisabledReason("Closed.");
    stubCommon();
    const root = document.createElement("div");
    renderRoute(root, signedInStore(), routerAt("/"));
    await settle();
    expect(root.querySelectorAll(".banner-warning").length).toBe(1);
    expect(root.firstElementChild?.classList.contains("banner-warning")).toBe(true);
    expect(root.querySelector(".layout")).not.toBeNull();
  });

  test("renders the projects page on /projects", async () => {
    stubCommon();
    const root = document.createElement("div");
    renderRoute(root, signedInStore(), routerAt("/projects"));
    await settle();
    expect(root.querySelector(".page h1")?.textContent).toBe("Projects");
  });

  test("renders a project detail on /projects/:id", async () => {
    stubCommon({
      "GET /api/projects/p1": () => ({
        status: 200,
        body: {
          id: "p1",
          name: "P",
          status: "completed",
          repository_reference: null,
          repo_url: null,
          fix_records: null,
          error_message: null,
          rejection_reason: null,
          report: null,
          activity: null,
          transcript_path: null,
        },
      }),
    });
    const root = document.createElement("div");
    renderRoute(root, signedInStore(), routerAt("/projects/p1"));
    await settle();
    expect(root.querySelector(".page h1")?.textContent).toBe("P");
  });

  test("renders the account page on /account", async () => {
    stubCommon();
    const root = document.createElement("div");
    renderRoute(root, signedInStore(), routerAt("/account"));
    await settle();
    expect(root.querySelector(".page h1")?.textContent).toBe("Account");
  });

  test("renders a team detail on /teams/:id", async () => {
    stubCommon({
      "GET /api/teams/t1": () => ({ status: 200, body: { id: "t1", name: "T", role: "leader" } }),
      "GET /api/teams/t1/members": () => ({ status: 200, body: [] }),
    });
    const root = document.createElement("div");
    renderRoute(root, signedInStore(), routerAt("/teams/t1"));
    await settle();
    expect(root.querySelector(".page h1")?.textContent).toBe("T");
  });

  test("renders the knowledge base on /teams/:id/knowledge", () => {
    stubCommon();
    const root = document.createElement("div");
    renderRoute(root, signedInStore(), routerAt("/teams/t1/knowledge"));
    expect(root.querySelector(".page h1")?.textContent).toBe("Knowledge base");
  });

  test("/knowledge redirects to the only team's knowledge base", async () => {
    stubCommon({
      "GET /api/me/teams": () => ({
        status: 200,
        body: [{ team_id: "t9", team_name: "Solo", role: "leader" }],
      }),
    });
    const root = document.createElement("div");
    const router = routerAt("/knowledge");
    renderRoute(root, signedInStore(), router);
    await settle();
    expect(router.currentPath()).toBe("/teams/t9/knowledge");
    expect(globalThis.location.pathname).toBe("/teams/t9/knowledge");
  });

  test("shows a not-found page inside the shell for an unknown signed-in path", () => {
    stubCommon();
    const root = document.createElement("div");
    renderRoute(root, signedInStore(), routerAt("/nope"));
    expect(root.querySelector(".page h1")?.textContent).toBe("Not found");
  });

  test("redirects /login to / when already signed in", async () => {
    stubCommon();
    const root = document.createElement("div");
    const router = routerAt("/login");
    const store = signedInStore();
    router.start(() => renderRoute(root, store, router));
    renderRoute(root, store, router);
    await settle();
    // Redirected to the feed rather than showing the login page.
    expect(router.currentPath()).toBe("/");
    expect(root.querySelector(".auth-page")).toBeNull();
  });
});

describe("session restore screens", () => {
  function storedStore(): SessionStore {
    const storage = new FakeStorage();
    storage.setItem("paperstein.token", "jwt-persisted");
    return new Store(storage);
  }

  test("shows Loading… (not the login form) while /me is in flight", async () => {
    stubRoutes({});
    const store = storedStore();
    const root = document.createElement("div");
    renderRoute(root, store, routerAt("/projects"));
    expect(root.querySelector("[aria-live]")?.textContent).toBe("Loading…");
    expect(root.querySelector("input")).toBeNull();
    expect(document.title).toBe("Loading · Paperstein");
  });

  test("a network failure keeps the token and offers retry and log out", async () => {
    globalThis.fetch = (() => Promise.reject(new TypeError("offline"))) as unknown as typeof fetch;
    const store = storedStore();
    const root = document.createElement("div");
    await mountApp(root, store, routerAt("/"));
    expect(store.accessToken).toBe("jwt-persisted");
    expect(root.querySelector(".error")?.textContent).toContain("unreachable");
    expect(document.title).toBe("Paperstein");

    stubCommon();
    const [retry, logOut] = [...root.querySelectorAll("button")];
    retry?.dispatchEvent(new Event("click"));
    await settle();
    expect(root.querySelector(".layout")).not.toBeNull();
    expect(logOut).toBeDefined();
  });

  test("log out from the failure screen clears the token", async () => {
    stubRoutes({ "GET /api/me": () => ({ status: 502, body: "<html>" }) });
    const store = storedStore();
    const root = document.createElement("div");
    await mountApp(root, store, routerAt("/"));
    root.querySelectorAll("button")[1]?.dispatchEvent(new Event("click"));
    expect(store.accessToken).toBe("");
    expect(root.querySelector(".auth-page h2")?.textContent).toBe("Log in");
  });

  test("a 401 while restoring signs out and explains the expiry", async () => {
    stubRoutes({ "GET /api/me": () => ({ status: 401, body: { detail: "bad" } }) });
    const store = storedStore();
    const root = document.createElement("div");
    await mountApp(root, store, routerAt("/"));
    expect(store.accessToken).toBe("");
    expect(root.textContent).toContain("Your session expired. Please log in again.");
  });
});

describe("deep links, expiry and navigation", () => {
  const LOGIN = {
    "POST /api/sessions": () => ({
      status: 200,
      body: { access_token: "jwt", token_type: "bearer", user: TEST_USER },
    }),
  };

  function submitLogin(root: HTMLElement): void {
    const inputs = root.querySelectorAll("input");
    (inputs[0] as HTMLInputElement).value = "alice";
    (inputs[1] as HTMLInputElement).value = "pw";
    // Login is a real <form> since #109; submit it the way Enter would.
    root.querySelector(".auth-page form")?.dispatchEvent(new Event("submit", { cancelable: true }));
  }

  test("a protected URL opened signed out returns there after login", async () => {
    stubCommon(LOGIN);
    const root = document.createElement("div");
    const router = routerAt("/account");
    await mountApp(root, signedOutStore(), router);
    expect(router.currentPath()).toBe("/login");
    submitLogin(root);
    await settle();
    expect(router.currentPath()).toBe("/account");
    expect(root.querySelector(".page h1")?.textContent).toBe("Account");
    expect(document.title).toBe("Account · Paperstein");
  });

  test("an unknown signed-out URL goes to login without being remembered", async () => {
    stubCommon(LOGIN);
    const root = document.createElement("div");
    const router = routerAt("/nope");
    const store = signedOutStore();
    await mountApp(root, store, router);
    expect(router.currentPath()).toBe("/login");
    expect(store.returnTo).toBeNull();
    expect(root.querySelector(".auth-page h2")?.textContent).toBe("Log in");
  });

  test("logging out lands on /login and forgets the page", async () => {
    stubCommon();
    const store = signedInStore();
    const root = document.createElement("div");
    const router = routerAt("/account");
    await mountApp(root, store, router);
    await settle();
    root.querySelector(".who button")?.dispatchEvent(new Event("click"));
    await settle();
    expect(router.currentPath()).toBe("/login");
    expect(store.returnTo).toBeNull();
  });

  test("a 401 mid-session signs out and shows the expiry message", async () => {
    let expired = false;
    stubCommon({
      ...LOGIN,
      "GET /api/me/projects": () =>
        expired ? { status: 200, body: [] } : { status: 401, body: { detail: "nope" } },
    });
    const store = signedInStore();
    const root = document.createElement("div");
    const router = routerAt("/projects");
    await mountApp(root, store, router);
    await settle();
    expect(store.isSignedIn).toBe(false);
    expect(router.currentPath()).toBe("/login");
    expect(root.querySelector("[role=alert]")?.textContent).toBe(
      "Your session expired. Please log in again.",
    );
    expired = true;
    submitLogin(root);
    await settle();
    expect(router.currentPath()).toBe("/projects");
  });

  test("a late 401 after logging out is ignored", async () => {
    stubCommon();
    const store = signedOutStore();
    await mountApp(document.createElement("div"), store, routerAt("/login"));
    const { request } = await import("../api/client.ts");
    stubRoutes({ "GET /api/me": () => ({ status: 401, body: { detail: "x" } }) });
    await request("/me", { token: "old" }).catch(() => undefined);
    expect(store.notice).toBeNull();
  });

  test("the logged-in 404 page links home and names itself", async () => {
    stubCommon();
    const root = document.createElement("div");
    renderRoute(root, signedInStore(), routerAt("/nope"));
    expect(root.querySelector(".page a[href='/']")?.textContent).toBe("Back to Home");
    expect(root.querySelector(".page")?.textContent).toContain("That page doesn't exist.");
    expect(document.title).toBe("Not found · Paperstein");
  });

  test("navigation moves focus to the h1 once per path and scrolls to top", async () => {
    stubCommon();
    const root = document.createElement("div");
    document.body.append(root);
    const router = routerAt("/");
    const scrolls: number[] = [];
    const original = globalThis.scrollTo;
    globalThis.scrollTo = ((_x: number, y: number) => {
      scrolls.push(y);
    }) as typeof globalThis.scrollTo;
    await mountApp(root, signedInStore(), router);
    await settle();
    const h1 = root.querySelector("h1");
    expect(h1?.getAttribute("tabindex")).toBe("-1");
    expect(document.activeElement).toBe(h1);
    expect(scrolls).toEqual([0]);
    // Re-rendering the same path (e.g. a session change) does not steal focus again.
    router.navigate("/");
    expect(scrolls).toEqual([0]);
    router.navigate("/projects");
    await settle();
    expect(scrolls).toEqual([0, 0]);
    globalThis.scrollTo = original;
    root.remove();
  });

  test("titles the signed-out sign-up page", () => {
    const root = document.createElement("div");
    renderRoute(root, signedOutStore(), routerAt("/signup"));
    expect(document.title).toBe("Sign up · Paperstein");
  });

  test("renders without a heading to focus", () => {
    const root = document.createElement("div");
    renderRoute(root, signedOutStore(), routerAt("/login"));
    expect(document.title).toBe("Log in · Paperstein");
  });
});

describe("restoreSession", () => {
  test("signs in when a persisted token resolves", async () => {
    stubRoutes({ "GET /api/me": () => ({ status: 200, body: TEST_USER }) });
    const storage = new FakeStorage();
    storage.setItem("paperstein.token", "jwt-persisted");
    const store: SessionStore = new Store(storage);
    await restoreSession(store);
    expect(store.isSignedIn).toBe(true);
  });

  test("keeps the token when /me fails for a non-401 reason", async () => {
    stubRoutes({ "GET /api/me": () => ({ status: 503, body: { detail: "down" } }) });
    const storage = new FakeStorage();
    storage.setItem("paperstein.token", "jwt-keep");
    const store: SessionStore = new Store(storage);
    await restoreSession(store);
    expect(store.accessToken).toBe("jwt-keep");
    expect(store.restoreError).not.toBeNull();
  });

  test("clears an invalid token", async () => {
    stubRoutes({ "GET /api/me": () => ({ status: 401, body: { detail: "bad" } }) });
    const storage = new FakeStorage();
    storage.setItem("paperstein.token", "jwt-bad");
    const store: SessionStore = new Store(storage);
    await restoreSession(store);
    expect(store.isSignedIn).toBe(false);
    expect(store.accessToken).toBe("");
  });

  test("does nothing without a token", async () => {
    const store = signedOutStore();
    await restoreSession(store);
    expect(store.isSignedIn).toBe(false);
  });

  test("does nothing when already signed in", async () => {
    const store = signedInStore();
    await restoreSession(store);
    expect(store.isSignedIn).toBe(true);
  });
});

describe("mountApp", () => {
  test("no-op when root is null", async () => {
    await expect(mountApp(null)).resolves.toBeUndefined();
  });

  test("renders login when signed out and swaps to the app on sign-in", async () => {
    stubCommon();
    const store = signedOutStore();
    const root = document.createElement("div");
    await mountApp(root, store, routerAt("/"));
    expect(root.querySelector(".auth-page")).not.toBeNull();

    store.signIn("jwt", TEST_USER);
    await settle();
    expect(root.querySelector(".layout")).not.toBeNull();
    expect(root.querySelector(".auth-page")).toBeNull();
  });

  test("restores a persisted session on mount", async () => {
    stubCommon();
    const storage = new FakeStorage();
    storage.setItem("paperstein.token", "jwt-persisted");
    const store: SessionStore = new Store(storage);
    const root = document.createElement("div");
    await mountApp(root, store, routerAt("/"));
    await settle();
    expect(root.querySelector(".layout")).not.toBeNull();
  });

  test("navigating via the router re-renders the page", async () => {
    stubCommon();
    const store = signedInStore();
    const root = document.createElement("div");
    const router = routerAt("/");
    await mountApp(root, store, router);
    await settle();
    router.navigate("/account");
    await settle();
    expect(root.querySelector(".page h1")?.textContent).toBe("Account");
  });

  test("defaults the session and router when omitted", async () => {
    const root = document.createElement("div");
    await mountApp(root);
    expect(root.querySelector(".auth-page")).not.toBeNull();
  });

  test("logging in from the login page navigates into the app", async () => {
    stubCommon({
      "POST /api/sessions": () => ({
        status: 200,
        body: { access_token: "jwt", token_type: "bearer", user: TEST_USER },
      }),
    });
    const store = signedOutStore();
    const root = document.createElement("div");
    const router = routerAt("/login");
    await mountApp(root, store, router);
    const inputs = root.querySelectorAll("input");
    (inputs[0] as HTMLInputElement).value = "alice";
    (inputs[1] as HTMLInputElement).value = "pw";
    submitFormOf(root.querySelector(".auth-page button"));
    await settle();
    // Signed in → navigated to "/" and the shell is shown.
    expect(router.currentPath()).toBe("/");
    expect(root.querySelector(".layout")).not.toBeNull();
  });

  test("the shell log-out button returns to the login page", async () => {
    stubCommon();
    const store = signedInStore();
    const root = document.createElement("div");
    await mountApp(root, store, routerAt("/"));
    await settle();
    root.querySelector(".who button")?.dispatchEvent(new Event("click"));
    await settle();
    expect(root.querySelector(".auth-page")).not.toBeNull();
  });

  test("the not-found page's log-out works", async () => {
    stubCommon();
    const store = signedInStore();
    const root = document.createElement("div");
    await mountApp(root, store, routerAt("/no-such-page"));
    await settle();
    expect(root.querySelector(".page h1")?.textContent).toBe("Not found");
    root.querySelector(".who button")?.dispatchEvent(new Event("click"));
    await settle();
    expect(root.querySelector(".auth-page")).not.toBeNull();
  });
});

describe("mountApp config", () => {
  test("fetches /api/config once and shows the notice when submissions are off", async () => {
    const { calls } = stubCommon({
      "GET /api/config": () => ({
        status: 200,
        body: { submissions_enabled: false, submissions_disabled_reason: "Closed." },
      }),
    });
    const root = document.createElement("div");
    await mountApp(root, signedInStore(), routerAt("/"));
    await settle();
    expect(calls.filter(([url]) => url === "/api/config")).toHaveLength(1);
    expect(root.querySelectorAll(".banner-warning")).toHaveLength(1);
    expect(root.querySelector(".banner-warning")?.textContent).toContain("Closed.");
  });

  test("assumes enabled when /api/config fails: no notice", async () => {
    stubCommon({ "GET /api/config": () => ({ status: 500, body: { detail: "x" } }) });
    const root = document.createElement("div");
    await mountApp(root, signedInStore(), routerAt("/"));
    await settle();
    expect(root.querySelector(".banner-warning")).toBeNull();
  });
});
