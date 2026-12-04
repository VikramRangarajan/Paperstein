import { describe, expect, test } from "bun:test";
import type { CurrentUserResponse } from "../api/types.ts";
import { buildShell } from "./shell.ts";

const USER: CurrentUserResponse = { id: "u", name: "Alice Chen", username: "alice" };

describe("buildShell", () => {
  test("renders the sidebar, nav links, content, and the user", () => {
    const content = document.createElement("section");
    content.textContent = "page body";
    const shell = buildShell(USER, "/projects", content, () => {});

    const hrefs = [...shell.querySelectorAll(".sidebar a")].map((a) => a.getAttribute("href"));
    expect(hrefs).toEqual(["/", "/projects", "/knowledge", "/account"]);
    expect(shell.querySelector(".content")?.textContent).toContain("page body");
    expect(shell.querySelector(".who")?.textContent).toContain("Alice Chen");
  });

  test("marks the active nav entry", () => {
    const shell = buildShell(USER, "/projects", document.createElement("div"), () => {});
    const active = shell.querySelector("a.active");
    expect(active?.getAttribute("href")).toBe("/projects");
  });

  test("home is active only on the root path", () => {
    const onProjects = buildShell(USER, "/projects", document.createElement("div"), () => {});
    expect(onProjects.querySelector('a[href="/"]')?.classList.contains("active")).toBe(false);
    const onHome = buildShell(USER, "/", document.createElement("div"), () => {});
    expect(onHome.querySelector('a[href="/"]')?.classList.contains("active")).toBe(true);
  });

  test("team knowledge pages highlight Knowledge base, not Account", () => {
    for (const path of ["/knowledge", "/teams/t1/knowledge", "/teams/t1/knowledge/"]) {
      const shell = buildShell(USER, path, document.createElement("div"), () => {});
      const active = [...shell.querySelectorAll("a.active")].map((a) => a.getAttribute("href"));
      expect(active).toEqual(["/knowledge"]);
    }
  });

  test("other team pages highlight Account", () => {
    const shell = buildShell(USER, "/teams/t1", document.createElement("div"), () => {});
    const active = shell.querySelector("a.active");
    expect(active?.getAttribute("href")).toBe("/account");
    expect(active?.getAttribute("aria-current")).toBe("page");
  });

  test("a sibling path prefix does not highlight Projects", () => {
    const shell = buildShell(USER, "/projectsx", document.createElement("div"), () => {});
    expect(shell.querySelector("a.active")).toBeNull();
  });

  test("the log-out button invokes the callback", () => {
    let signedOut = false;
    const shell = buildShell(USER, "/", document.createElement("div"), () => {
      signedOut = true;
    });
    shell.querySelector(".who button")?.dispatchEvent(new Event("click"));
    expect(signedOut).toBe(true);
  });
});
