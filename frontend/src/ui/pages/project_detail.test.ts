import { afterEach, describe, expect, mock, test } from "bun:test";
import type { ProjectDetailResponse } from "../../api/types.ts";
import { settle, signedInStore, stubRoutes } from "../test_support.ts";
import { buildProjectDetailPage } from "./project_detail.ts";

const FULL: ProjectDetailResponse = {
  id: "p1",
  name: "Attention",
  status: "completed",
  visibility: "public",
  repository_reference: { id: "r", host_url: "https://github.com/a/b", owner: "a", name: "b" },
  repo_url: "https://github.com/bot/b",
  fix_records: [{ id: "f", category: "dependencies", summary: "pinned deps" }],
  error_message: null,
  rejection_reason: null,
  report: {
    id: "rep",
    reproduced: [],
    not_reproduced: [],
    repo_url: null,
    rejected_for_resources: false,
    rejection_reason: null,
    summary: "1 of 2 reproduced",
  },
  activity: null,
  transcript_path: null,
};

function stub(
  project: ProjectDetailResponse,
  extra: Record<string, () => { status: number; body: unknown }> = {},
) {
  return stubRoutes({
    "GET /api/projects/p1": () => ({ status: 200, body: project }),
    ...extra,
  });
}

afterEach(() => mock.restore());

describe("project detail page", () => {
  test("shows status, repo, fixes, and report for a completed project", async () => {
    stub(FULL);
    const page = buildProjectDetailPage(signedInStore(), "p1", () => {});
    await settle();
    const text = page.textContent ?? "";
    expect(text).toContain("completed");
    expect(text).toContain("https://github.com/bot/b");
    expect(text).toContain("pinned deps");
    expect(text).toContain("1 of 2 reproduced");
  });

  test("shows activity and transcript rows when present, omits them otherwise", async () => {
    stub({
      ...FULL,
      status: "running",
      activity: "running baseline",
      transcript_path: "transcripts/p1.md",
    });
    const page = buildProjectDetailPage(signedInStore(), "p1", () => {});
    await settle();
    const text = page.textContent ?? "";
    expect(text).toContain("Activity");
    expect(text).toContain("running baseline");
    expect(text).toContain("Transcript");
    expect(text).toContain("transcripts/p1.md");

    stub(FULL);
    const bare = buildProjectDetailPage(signedInStore(), "p1", () => {});
    await settle();
    expect(bare.textContent ?? "").not.toContain("Activity");
    expect(bare.textContent ?? "").not.toContain("Transcript");
  });

  test("shows error and rejection rows when present", async () => {
    stub({
      ...FULL,
      status: "failed",
      fix_records: null,
      report: null,
      error_message: "install failed",
      rejection_reason: "needs a GPU",
    });
    const page = buildProjectDetailPage(signedInStore(), "p1", () => {});
    await settle();
    const text = page.textContent ?? "";
    expect(text).toContain("install failed");
    expect(text).toContain("needs a GPU");
  });

  test("visibility dropdown defaults to the project's stored visibility", async () => {
    stub({ ...FULL, visibility: "public" });
    const page = buildProjectDetailPage(signedInStore(), "p1", () => {});
    await settle();
    const manage = [...page.querySelectorAll("section.card")].find((c) =>
      c.querySelector("h2")?.textContent?.startsWith("Manage"),
    ) as HTMLElement;
    expect((manage.querySelector("select") as HTMLSelectElement).value).toBe("public");
    // And it reflects a private project rather than always the first option.
    stub({ ...FULL, visibility: "private" });
    const privatePage = buildProjectDetailPage(signedInStore(), "p1", () => {});
    await settle();
    const privateManage = [...privatePage.querySelectorAll("section.card")].find((c) =>
      c.querySelector("h2")?.textContent?.startsWith("Manage"),
    ) as HTMLElement;
    expect((privateManage.querySelector("select") as HTMLSelectElement).value).toBe("private");
  });

  test("saving changes PATCHes name and visibility", async () => {
    const { calls } = stub(FULL, {
      "PATCH /api/projects/p1": () => ({
        status: 200,
        body: { id: "p1", name: "N", status: "completed" },
      }),
    });
    const page = buildProjectDetailPage(signedInStore(), "p1", () => {});
    await settle();
    const manage = [...page.querySelectorAll("section.card")].find((c) =>
      c.querySelector("h2")?.textContent?.startsWith("Manage"),
    ) as HTMLElement;
    (manage.querySelector('input[type="text"]') as HTMLInputElement).value = "Edited";
    (manage.querySelector("select") as HTMLSelectElement).value = "public";
    [...manage.querySelectorAll("button")]
      .find((b) => b.textContent === "Save changes")
      ?.dispatchEvent(new Event("click"));
    await settle();
    const patch = calls.find(
      ([url, init]) => url === "/api/projects/p1" && init.method === "PATCH",
    );
    expect(patch).toBeDefined();
    expect(JSON.parse(patch?.[1].body as string)).toEqual({ name: "Edited", visibility: "public" });
  });

  test("delete requires confirm, then DELETEs and navigates to /projects", async () => {
    const { calls } = stub(FULL, {
      "DELETE /api/projects/p1": () => ({ status: 204, body: undefined }),
    });
    let navigated = "";
    const page = buildProjectDetailPage(signedInStore(), "p1", (p) => {
      navigated = p;
    });
    await settle();
    const manage = [...page.querySelectorAll("section.card")].find((c) =>
      c.querySelector("h2")?.textContent?.startsWith("Manage"),
    ) as HTMLElement;
    const del = [...manage.querySelectorAll("button")].find(
      (b) => b.textContent === "Delete project",
    ) as HTMLButtonElement;
    del.dispatchEvent(new Event("click"));
    await settle();
    expect(manage.querySelector(".error")?.textContent).toContain("Tick the confirm");
    (manage.querySelector('input[type="checkbox"]') as HTMLInputElement).checked = true;
    del.dispatchEvent(new Event("click"));
    await settle();
    expect(
      calls.some(([url, init]) => url === "/api/projects/p1" && init.method === "DELETE"),
    ).toBe(true);
    expect(navigated).toBe("/projects");
  });
});
