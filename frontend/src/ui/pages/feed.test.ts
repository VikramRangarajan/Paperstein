import { afterEach, describe, expect, mock, test } from "bun:test";
import { settle, signedInStore, stubRoutes } from "../test_support.ts";
import { buildFeedPage } from "./feed.ts";

afterEach(() => mock.restore());

describe("feed page", () => {
  test("lists public projects with status and kb count", async () => {
    stubRoutes({
      "GET /api/feed": () => ({
        status: 200,
        body: [
          { id: "p1", status: "completed", kb_add_count: 2 },
          { id: "p2", status: "failed", kb_add_count: 0 },
        ],
      }),
    });
    const page = buildFeedPage(signedInStore());
    await settle();
    const links = [...page.querySelectorAll(".list a")].map((a) => a.getAttribute("href"));
    expect(links).toEqual(["/projects/p1", "/projects/p2"]);
    expect(page.textContent).toContain("2 team(s) saved this");
  });

  test("shows an empty state with no public projects", async () => {
    stubRoutes({ "GET /api/feed": () => ({ status: 200, body: [] }) });
    const page = buildFeedPage(signedInStore());
    await settle();
    expect(page.querySelector(".empty")?.textContent).toContain("No public projects");
  });

  test("shows an error when the feed fails to load", async () => {
    stubRoutes({ "GET /api/feed": () => ({ status: 500, body: { detail: "down" } }) });
    const page = buildFeedPage(signedInStore());
    await settle();
    expect(page.querySelector(".error")?.textContent).toContain("Error 500");
  });
});
