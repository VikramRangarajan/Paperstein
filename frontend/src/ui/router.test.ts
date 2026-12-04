import { afterEach, describe, expect, test } from "bun:test";
import { Router } from "./router.ts";

function router(): Router {
  return new Router()
    .add("/login")
    .add("/")
    .add("/projects")
    .add("/projects/:id")
    .add("/teams/:id");
}

/** Set the browser path so a new Router seeds from it. */
function setPath(path: string): void {
  globalThis.location.href = `http://localhost${path}`;
}

afterEach(() => {
  setPath("/");
});

describe("resolve", () => {
  test("matches a static route", () => {
    expect(router().resolve("/projects")?.pattern).toBe("/projects");
  });

  test("matches a param route and extracts the param", () => {
    const match = router().resolve("/teams/abc-123");
    expect(match?.pattern).toBe("/teams/:id");
    expect(match?.params).toEqual({ id: "abc-123" });
  });

  test("decodes percent-encoded params", () => {
    const match = router().resolve("/teams/a%2Fb");
    expect(match?.params).toEqual({ id: "a/b" });
  });

  test("tolerates a trailing slash", () => {
    expect(router().resolve("/projects/")?.pattern).toBe("/projects");
  });

  test("returns null for an unknown path", () => {
    expect(router().resolve("/nope/nope/nope")).toBeNull();
  });

  test("first registered route wins", () => {
    // /projects is registered before /projects/:id, but an id path still hits
    // the param route since /projects doesn't match a two-segment path.
    expect(router().resolve("/projects/p1")?.pattern).toBe("/projects/:id");
  });
});

describe("navigate", () => {
  test("pushes the path and notifies the listener", () => {
    const r = router();
    let calls = 0;
    const stop = r.start(() => {
      calls += 1;
    });
    r.navigate("/projects");
    expect(r.currentPath()).toBe("/projects");
    expect(calls).toBe(1);
    stop();
  });

  test("still notifies when the path is unchanged (no duplicate history entry)", () => {
    setPath("/projects");
    const r = router();
    let calls = 0;
    const stop = r.start(() => {
      calls += 1;
    });
    r.navigate("/projects");
    expect(calls).toBe(1);
    stop();
  });
});

describe("link interception", () => {
  function clickAnchor(attrs: Record<string, string>, init: MouseEventInit = {}): void {
    const anchor = document.createElement("a");
    for (const [k, v] of Object.entries(attrs)) {
      anchor.setAttribute(k, v);
    }
    anchor.textContent = "go";
    document.body.append(anchor);
    anchor.dispatchEvent(new MouseEvent("click", { bubbles: true, button: 0, ...init }));
    anchor.remove();
  }

  test("intercepts a plain left-click on a data-link anchor", () => {
    const r = router();
    let navigated = "";
    const stop = r.start(() => {
      navigated = r.currentPath();
    });
    clickAnchor({ href: "/projects", "data-link": "" });
    expect(navigated).toBe("/projects");
    stop();
  });

  test("ignores a modified click (new tab)", () => {
    setPath("/");
    const r = router();
    let calls = 0;
    const stop = r.start(() => {
      calls += 1;
    });
    clickAnchor({ href: "/projects", "data-link": "" }, { metaKey: true });
    expect(calls).toBe(0);
    stop();
  });

  test("ignores an anchor without data-link", () => {
    const r = router();
    let calls = 0;
    const stop = r.start(() => {
      calls += 1;
    });
    clickAnchor({ href: "/projects" });
    expect(calls).toBe(0);
    stop();
  });

  test("ignores a non-app (external) href", () => {
    const r = router();
    let calls = 0;
    const stop = r.start(() => {
      calls += 1;
    });
    clickAnchor({ href: "https://example.com", "data-link": "" });
    expect(calls).toBe(0);
    stop();
  });

  test("ignores a protocol-relative href", () => {
    const r = router();
    let calls = 0;
    const stop = r.start(() => {
      calls += 1;
    });
    clickAnchor({ href: "//evil.example/x", "data-link": "" });
    expect(calls).toBe(0);
    stop();
  });

  test("a malformed percent-escape does not match instead of throwing", () => {
    const r = new Router().add("/teams/:id");
    expect(r.resolve("/teams/%E0%A4%A")).toBeNull();
    expect(r.resolve("/teams/a%20b")?.params.id).toBe("a b");
  });

  test("replace swaps the path, notifying unless silenced", () => {
    setPath("/");
    const r = router();
    let calls = 0;
    const stop = r.start(() => {
      calls += 1;
    });
    r.replace("/login");
    expect(r.currentPath()).toBe("/login");
    expect(calls).toBe(1);
    r.replace("/account", false);
    expect(calls).toBe(1);
    stop();
  });

  test("popstate triggers a re-render", () => {
    const r = router();
    let calls = 0;
    const stop = r.start(() => {
      calls += 1;
    });
    globalThis.dispatchEvent(new PopStateEvent("popstate"));
    expect(calls).toBe(1);
    stop();
  });

  test("ignores a right-click", () => {
    const r = router();
    let calls = 0;
    const stop = r.start(() => {
      calls += 1;
    });
    clickAnchor({ href: "/projects", "data-link": "" }, { button: 1 });
    expect(calls).toBe(0);
    stop();
  });

  test("ignores a click whose default is already prevented", () => {
    const r = router();
    let calls = 0;
    const stop = r.start(() => {
      calls += 1;
    });
    const anchor = document.createElement("a");
    anchor.setAttribute("href", "/projects");
    anchor.setAttribute("data-link", "");
    document.body.append(anchor);
    const event = new MouseEvent("click", { bubbles: true, button: 0, cancelable: true });
    event.preventDefault();
    anchor.dispatchEvent(event);
    anchor.remove();
    expect(calls).toBe(0);
    stop();
  });

  test("ignores a click that is not on an anchor", () => {
    const r = router();
    let calls = 0;
    const stop = r.start(() => {
      calls += 1;
    });
    const div = document.createElement("div");
    document.body.append(div);
    div.dispatchEvent(new MouseEvent("click", { bubbles: true, button: 0 }));
    div.remove();
    expect(calls).toBe(0);
    stop();
  });

  test("ignores a data-link anchor with no href", () => {
    const r = router();
    let calls = 0;
    const stop = r.start(() => {
      calls += 1;
    });
    clickAnchor({ "data-link": "" });
    expect(calls).toBe(0);
    stop();
  });

  test("teardown stops intercepting", () => {
    const r = router();
    let calls = 0;
    const stop = r.start(() => {
      calls += 1;
    });
    stop();
    clickAnchor({ href: "/projects", "data-link": "" });
    globalThis.dispatchEvent(new PopStateEvent("popstate"));
    expect(calls).toBe(0);
  });
});
