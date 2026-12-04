import { afterEach, describe, expect, mock, test } from "bun:test";
import type { Experiment, ProjectDetailResponse, ProjectStatus } from "../../api/types.ts";
import {
  type StubReply,
  settle,
  signedInStore,
  stubRoutes,
  submitFormOf,
} from "../test_support.ts";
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
  paper_source_ref: "arXiv:1607.01759",
  analysis: null,
  experiments: [],
  can_manage: true,
};

const EXPERIMENT: Experiment = {
  id: "e1",
  name: "Table 1",
  number: 1,
  hyperparameters: { lr: 0.1, layers: [1, 2], opt: { name: "sgd" } },
  config_found: true,
  paper_metrics: { acc: 0.91, f1: 0.5 },
  reproduced: true,
  runs: [
    {
      id: "r1",
      variant: "baseline",
      status: "succeeded",
      metrics: { acc: 0.5 },
      created_at: "",
      finished_at: "",
    },
    {
      id: "r2",
      variant: "baseline",
      status: "succeeded",
      metrics: { acc: 0.6123456, loss: 1 },
      created_at: "",
      finished_at: "",
    },
    {
      id: "r3",
      variant: "baseline",
      status: "failed",
      metrics: {},
      created_at: "",
      finished_at: null,
    },
    {
      id: "r4",
      variant: "fixed",
      status: "succeeded",
      metrics: { acc: 0.9 },
      created_at: "",
      finished_at: "",
    },
  ],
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

  test("names the page after the project and hides Manage for non-managers", async () => {
    stub({ ...FULL, can_manage: false });
    const page = buildProjectDetailPage(signedInStore(), "p1", () => {});
    await settle();
    expect(page.querySelector("h1")?.textContent).toBe("Attention");
    expect(document.title).toBe("Attention · Paperstein");
    expect(page.textContent).not.toContain("Manage");
    expect(page.textContent).toContain("Public");
    expect(page.querySelector(".page-head button")?.textContent).toBe("Reload");
  });

  test("shows the paper link with the remaining text muted, or a dash", async () => {
    stub({ ...FULL, paper_source_ref: "Reproduce Table 1 of arXiv:1706.03762v2." });
    const page = buildProjectDetailPage(signedInStore(), "p1", () => {});
    await settle();
    const paper = page.querySelector(".paper-ref") as HTMLElement;
    expect(paper.querySelector("a")?.getAttribute("href")).toBe(
      "https://arxiv.org/abs/1706.03762v2",
    );
    expect(paper.querySelector(".muted")?.textContent).toBe("Reproduce Table 1 of");

    stub({ ...FULL, paper_source_ref: "see the appendix" });
    const text = buildProjectDetailPage(signedInStore(), "p1", () => {});
    await settle();
    expect(text.querySelector(".paper-ref a")).toBeNull();
    expect(text.querySelector(".paper-ref .muted")?.textContent).toBe("see the appendix");

    stub({ ...FULL, paper_source_ref: "" });
    const empty = buildProjectDetailPage(signedInStore(), "p1", () => {});
    await settle();
    expect(empty.querySelector(".paper-ref")).toBeNull();
    expect(empty.textContent).toContain("Paper—");
  });

  test("shows a positive Fixed − Paper difference with a plus sign", async () => {
    const fixed = { ...EXPERIMENT.runs[3], metrics: { acc: 0.915 } };
    stub({ ...FULL, experiments: [{ ...EXPERIMENT, runs: [fixed] }] });
    const page = buildProjectDetailPage(signedInStore(), "p1", () => {});
    await settle();
    const heads = [...page.querySelectorAll(".experiment thead th")].map((h) => h.textContent);
    expect(heads.at(-1)).toBe("Fixed − Paper");
    expect(page.querySelector(".experiment .delta")?.textContent).toBe("+0.005");
  });

  test("hides the Paper column when the experiment has no paper metrics", async () => {
    stub({
      ...FULL,
      experiments: [{ ...EXPERIMENT, paper_metrics: {} }],
    });
    const page = buildProjectDetailPage(signedInStore(), "p1", () => {});
    await settle();
    const heads = [...page.querySelectorAll(".experiment thead th")].map((h) => h.textContent);
    expect(heads).toEqual(["Metric", "Baseline", "Fixed"]);
    const first = page.querySelector(".experiment tbody tr") as HTMLElement;
    expect(first.children).toHaveLength(3);
  });

  test("shows a Saved notice after saving changes", async () => {
    stub(FULL, {
      "PATCH /api/projects/p1": () => ({ status: 200, body: { id: "p1", name: "N" } }),
    });
    const page = buildProjectDetailPage(signedInStore(), "p1", () => {});
    await settle();
    submitFormOf(
      [...page.querySelectorAll("button")].find((b) => b.textContent === "Save changes"),
    );
    await settle();
    expect(page.querySelector(".status")?.textContent).toBe("Saved.");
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
    expect(text).not.toContain("transcripts/p1.md");
    expect(page.querySelector("button")?.textContent).toBe("Reload");

    stub(FULL);
    const bare = buildProjectDetailPage(signedInStore(), "p1", () => {});
    await settle();
    expect(bare.textContent ?? "").not.toContain("Activity");
    expect(bare.textContent ?? "").not.toContain("Transcript");
  });

  test("shows the activity row for submitted projects and hides it once finished", async () => {
    for (const status of ["submitted", "running"] as ProjectStatus[]) {
      stub({ ...FULL, status, activity: "Analyzing paper" });
      const page = buildProjectDetailPage(signedInStore(), "p1", () => {});
      await settle();
      expect(page.textContent ?? "").toContain("Analyzing paper");
    }
    for (const status of ["completed", "failed", "rejected"] as ProjectStatus[]) {
      stub({ ...FULL, status, activity: "Analyzing paper and cloning fastText fork" });
      const page = buildProjectDetailPage(signedInStore(), "p1", () => {});
      await settle();
      expect(page.textContent ?? "").not.toContain("Activity");
      expect(page.textContent ?? "").not.toContain("Analyzing paper");
    }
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
    submitFormOf(
      [...manage.querySelectorAll("button")].find((b) => b.textContent === "Save changes"),
    );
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
    submitFormOf(del);
    await settle();
    expect(del.textContent).toBe("Really delete?");
    expect(calls.some(([, init]) => init.method === "DELETE")).toBe(false);
    submitFormOf(del);
    await settle();
    expect(
      calls.some(([url, init]) => url === "/api/projects/p1" && init.method === "DELETE"),
    ).toBe(true);
    expect(navigated).toBe("/projects");
  });

  test("labels the fork and the original, and hides a report repo equal to the fork", async () => {
    stub({
      ...FULL,
      report: {
        ...(FULL.report as NonNullable<typeof FULL.report>),
        repo_url: "https://github.com/bot/b",
      },
    });
    const page = buildProjectDetailPage(signedInStore(), "p1", () => {});
    await settle();
    const labels = [...page.querySelectorAll(".detail-label")].map((l) => l.textContent);
    expect(labels).toContain("Fixed code");
    expect(labels).toContain("Original repo");
    expect(labels).not.toContain("Report repo");
  });

  test("links the paper (arXiv and URL) and repo, plain text otherwise", async () => {
    stub({
      ...FULL,
      report: {
        ...(FULL.report as NonNullable<typeof FULL.report>),
        repo_url: "https://github.com/bot/r",
      },
    });
    const page = buildProjectDetailPage(signedInStore(), "p1", () => {});
    await settle();
    const hrefs = [...page.querySelectorAll("a")].map((a) => a.getAttribute("href"));
    expect(hrefs).toContain("https://arxiv.org/abs/1607.01759");
    expect(hrefs).toContain("https://github.com/bot/b");
    expect(hrefs).toContain("https://github.com/bot/r");

    stub({ ...FULL, paper_source_ref: "javascript:alert(1)", repo_url: null });
    const plain = buildProjectDetailPage(signedInStore(), "p1", () => {});
    await settle();
    expect([...plain.querySelectorAll("a")].map((a) => a.getAttribute("href"))).toEqual([
      "https://github.com/a/b",
    ]);
    expect(plain.textContent).toContain("javascript:alert(1)");
  });

  test("results show badges, metrics from latest succeeded runs, and failed status", async () => {
    stub({
      ...FULL,
      experiments: [
        EXPERIMENT,
        {
          ...EXPERIMENT,
          id: "e2",
          name: "Pending",
          reproduced: null,
          config_found: false,
          runs: [],
          hyperparameters: {},
        },
        {
          ...EXPERIMENT,
          id: "e3",
          name: "Nope",
          reproduced: false,
          runs: [
            {
              id: "x",
              variant: "fixed",
              status: "running",
              metrics: {},
              created_at: "",
              finished_at: null,
            },
          ],
        },
      ],
      report: {
        ...(FULL.report as NonNullable<typeof FULL.report>),
        reproduced: ["e1"],
        not_reproduced: ["e3", "unknown"],
      },
    });
    const page = buildProjectDetailPage(signedInStore(), "p1", () => {});
    await settle();
    const blocks = [...page.querySelectorAll(".experiment")];
    expect(blocks.map((b) => b.querySelector(".badge")?.textContent)).toEqual([
      "reproduced · It's alive!",
      "pending · waiting for lightning",
      "not reproduced · flatlined",
    ]);
    const rows = [...blocks[0].querySelectorAll("tbody tr")].map((tr) =>
      [...tr.children].map((c) => c.textContent),
    );
    expect(rows).toEqual([
      ["acc", "0.91", "0.6123 (latest run: failed)", "0.9", "-0.01"],
      ["f1", "0.5", "— (latest run: failed)", "—", "—"],
      ["loss", "—", "1 (latest run: failed)", "—", "—"],
    ]);
    expect(blocks[0].textContent).toContain("sgd");
    expect(blocks[1].textContent).toContain("No config found");
    expect(blocks[1].textContent).toContain("None recorded");
    expect(blocks[2].textContent).toContain("(latest run: running)");
    const text = page.textContent ?? "";
    expect(text).toContain("Reproduced");
    expect(text).toContain("Table 1");
    expect(text).toContain("Nope, Experiment 2");
  });

  test("shows an empty results state", async () => {
    stub(FULL);
    const page = buildProjectDetailPage(signedInStore(), "p1", () => {});
    await settle();
    expect(page.querySelector(".results .empty")?.textContent).toContain("No experiments");
  });

  test("renders analysis as headings, text, lists, and nested lists safely", async () => {
    stub({
      ...FULL,
      analysis: { goal: "<b>x</b>", steps: ["a", "b"], meta: { n: 3, ok: true, none: null } },
    });
    const page = buildProjectDetailPage(signedInStore(), "p1", () => {});
    await settle();
    const analysis = page.querySelector(".analysis") as HTMLElement;
    expect([...analysis.querySelectorAll("h3")].map((h) => h.textContent)).toEqual([
      "Goal",
      "Steps",
      "Meta",
    ]);
    expect(analysis.querySelector("b")).toBeNull();
    expect(analysis.textContent).toContain("<b>x</b>");
    expect(analysis.querySelectorAll("ul li").length).toBe(2);
    expect(analysis.querySelector("dl dt")?.textContent).toBe("n");
    expect(analysis.textContent).toContain("true");
    expect(analysis.textContent).toContain("—");
  });

  test("Reload re-fetches without any automatic refresh", async () => {
    const { calls } = stub(FULL);
    const page = buildProjectDetailPage(signedInStore(), "p1", () => {});
    await settle();
    const count = () => calls.filter(([u]) => u === "/api/projects/p1").length;
    expect(count()).toBe(1);
    await new Promise((r) => setTimeout(r, 50));
    expect(count()).toBe(1);
    (page.querySelector("button.small") as HTMLButtonElement).dispatchEvent(new Event("click"));
    await settle();
    expect(count()).toBe(2);
  });

  test("transcript loads only on click, with truncation note", async () => {
    const { calls } = stub(
      { ...FULL, transcript_path: "t.md" },
      {
        "GET /api/projects/p1/transcript": () => ({
          status: 200,
          body: { path: "t.md", content: "hello log", truncated: true },
        }),
      },
    );
    const page = buildProjectDetailPage(signedInStore(), "p1", () => {});
    await settle();
    expect(calls.some(([u]) => u.endsWith("/transcript"))).toBe(false);
    const show = [...page.querySelectorAll("button")].find(
      (b) => b.textContent === "Show transcript",
    );
    show?.dispatchEvent(new Event("click"));
    await settle();
    expect(page.querySelector("pre.transcript")?.textContent).toBe("hello log");
    expect(page.textContent).toContain("Transcript truncated.");
  });

  test("transcript shows a 403 message, other errors, and no truncation note", async () => {
    let reply: { status: number; body: unknown } = { status: 403, body: { detail: "no" } };
    stub({ ...FULL, transcript_path: "t.md" }, { "GET /api/projects/p1/transcript": () => reply });
    const page = buildProjectDetailPage(signedInStore(), "p1", () => {});
    await settle();
    const show = [...page.querySelectorAll("button")].find(
      (b) => b.textContent === "Show transcript",
    );
    show?.dispatchEvent(new Event("click"));
    await settle();
    expect(page.textContent).toContain("Only team members");
    reply = { status: 404, body: { detail: "none" } };
    show?.dispatchEvent(new Event("click"));
    await settle();
    expect(page.textContent).toContain("doesn't exist");
    reply = { status: 200, body: { path: "t.md", content: "x", truncated: false } };
    show?.dispatchEvent(new Event("click"));
    await settle();
    expect(page.textContent).not.toContain("truncated");
  });

  test("a non-ApiError transcript failure is shown", async () => {
    stub({ ...FULL, transcript_path: "t.md" });
    const page = buildProjectDetailPage(signedInStore(), "p1", () => {});
    await settle();
    globalThis.fetch = (() => Promise.reject(new Error("offline"))) as unknown as typeof fetch;
    [...page.querySelectorAll("button")]
      .find((b) => b.textContent === "Show transcript")
      ?.dispatchEvent(new Event("click"));
    await settle();
    expect(page.textContent).toContain("unreachable");
  });
});

describe("project detail auto-refresh", () => {
  const wait = (ms: number) => new Promise((r) => setTimeout(r, ms));
  const running: ProjectDetailResponse = { ...FULL, status: "running", report: null };

  function sequence(replies: Array<{ status: number; body: unknown }>) {
    let i = 0;
    return stubRoutes({
      "GET /api/projects/p1": () => replies[Math.min(i++, replies.length - 1)] as StubReply,
    });
  }

  test("a running project refreshes in place until it finishes", async () => {
    const { calls } = sequence([
      { status: 200, body: running },
      { status: 500, body: { detail: "blip" } },
      { status: 200, body: running },
      { status: 200, body: FULL },
    ]);
    const page = buildProjectDetailPage(signedInStore(), "p1", () => {}, 2);
    document.body.append(page);
    for (let i = 0; i < 100 && calls.length < 4; i += 1) {
      await wait(5);
    }
    await settle();
    expect(page.querySelector(".badge")?.textContent).toContain("completed");
    const fetched = calls.length;
    await wait(20);
    expect(calls.length).toBe(fetched);
    page.remove();
  });

  test("stops when the page is gone, and waits while a form has focus", async () => {
    const { calls } = sequence([{ status: 200, body: running }]);
    const page = buildProjectDetailPage(signedInStore(), "p1", () => {}, 15);
    document.body.append(page);
    await settle();
    page.querySelector<HTMLInputElement>("input")?.focus();
    await wait(40);
    expect(calls.length).toBe(1);
    page.remove();
    await wait(40);
    expect(calls.length).toBe(1);
  });

  test("a manual reload replaces the old refresh chain", async () => {
    const { calls } = sequence([{ status: 200, body: running }]);
    const page = buildProjectDetailPage(signedInStore(), "p1", () => {}, 100);
    document.body.append(page);
    await settle();
    page.querySelector<HTMLButtonElement>(".page-head button")?.click();
    await settle();
    await wait(150);
    page.remove();
    // One load, one reload, one tick from the reload's chain; the first chain stopped.
    expect(calls.length).toBe(3);
  });

  /** Build a running page and wait for the first load. */
  async function runningPage(
    replies: Array<{ status: number; body: unknown }>,
    refreshMs = 30,
  ): Promise<{ page: HTMLElement; calls: Array<unknown> }> {
    const { calls } = sequence(replies);
    const page = buildProjectDetailPage(signedInStore(), "p1", () => {}, refreshMs);
    document.body.append(page);
    await settle();
    return { page, calls };
  }
  const managed: ProjectDetailResponse = {
    ...running,
    experiments: [EXPERIMENT],
    transcript_path: "t",
  };

  test("an open details block keeps the page from being swapped", async () => {
    const { page, calls } = await runningPage([{ status: 200, body: managed }]);
    const details = page.querySelector("details") as HTMLDetailsElement;
    details.open = true;
    await wait(100);
    expect(calls.length).toBe(1);
    expect(page.querySelector("details")).toBe(details);
    details.open = false;
    await wait(100);
    expect(calls.length).toBeGreaterThan(1);
    page.remove();
  });

  test("a loaded transcript keeps the page from being swapped", async () => {
    const { calls } = stubRoutes({
      "GET /api/projects/p1": () => ({ status: 200, body: managed }),
      "GET /api/projects/p1/transcript": () => ({
        status: 200,
        body: { content: "log", truncated: false },
      }),
    });
    const page = buildProjectDetailPage(signedInStore(), "p1", () => {}, 30);
    document.body.append(page);
    await settle();
    [...page.querySelectorAll("button")]
      .find((b) => b.textContent === "Show transcript")
      ?.dispatchEvent(new Event("click"));
    await settle();
    const before = calls.length;
    await wait(100);
    expect(calls.length).toBe(before);
    expect(page.querySelector(".transcript")?.textContent).toBe("log");
    page.remove();
  });

  test("a dirty Manage form keeps the page from being swapped", async () => {
    const { page, calls } = await runningPage([{ status: 200, body: managed }]);
    const name = page.querySelector("form input") as HTMLInputElement;
    name.value = "Renamed";
    await wait(100);
    expect(calls.length).toBe(1);
    name.value = managed.name;
    const visibility = page.querySelector("form select") as HTMLSelectElement;
    visibility.value = "private";
    await wait(100);
    expect(calls.length).toBe(1);
    page.remove();
  });

  test("focus gained during the in-flight fetch blocks the swap", async () => {
    sequence([{ status: 200, body: managed }]);
    const stubbed = globalThis.fetch;
    let release: () => void = () => {};
    const gate = new Promise<void>((r) => {
      release = r;
    });
    let n = 0;
    globalThis.fetch = (async (...args: Parameters<typeof fetch>) => {
      n += 1;
      if (n === 2) {
        await gate;
      }
      return stubbed(...args);
    }) as typeof fetch;
    const page = buildProjectDetailPage(signedInStore(), "p1", () => {}, 30);
    document.body.append(page);
    await settle();
    await wait(60);
    expect(n).toBe(2);
    const marker = page.querySelector("h2");
    (page.querySelector("input") as HTMLInputElement).focus();
    release();
    await settle();
    expect(page.querySelector("h2")).toBe(marker);
    page.remove();
    globalThis.fetch = stubbed;
  });

  test.each([401, 403, 404])("status %d stops the loop", async (status) => {
    const { page, calls } = await runningPage([
      { status: 200, body: running },
      { status, body: { detail: "nope" } },
    ]);
    await wait(150);
    expect(calls.length).toBe(2);
    page.remove();
  });

  test("a 5xx keeps retrying", async () => {
    const { page, calls } = await runningPage([
      { status: 200, body: running },
      { status: 503, body: { detail: "down" } },
    ]);
    await wait(150);
    expect(calls.length).toBeGreaterThan(3);
    page.remove();
  });

  test("a hidden tab pauses fetching until visible again", async () => {
    let hidden = true;
    Object.defineProperty(document, "hidden", { configurable: true, get: () => hidden });
    const { page, calls } = await runningPage([{ status: 200, body: running }]);
    await wait(100);
    expect(calls.length).toBe(1);
    hidden = false;
    await wait(100);
    expect(calls.length).toBeGreaterThan(1);
    page.remove();
    Object.defineProperty(document, "hidden", { configurable: true, get: () => false });
  });

  test("a refresh keeps the Saved. notice", async () => {
    const { calls } = stubRoutes({
      "GET /api/projects/p1": () => ({ status: 200, body: managed }),
      "PATCH /api/projects/p1": () => ({ status: 200, body: managed }),
    });
    const page = buildProjectDetailPage(signedInStore(), "p1", () => {}, 30);
    document.body.append(page);
    await settle();
    submitFormOf(page.querySelector("form input"));
    await settle();
    expect(page.querySelector("[role=status]")?.textContent).toBe("Saved.");
    const before = calls.length;
    await wait(100);
    expect(calls.length).toBeGreaterThan(before);
    expect(page.querySelector("[role=status]")?.textContent).toBe("Saved.");
    page.remove();
  });

  test("a page removed during the in-flight fetch is left alone", async () => {
    sequence([{ status: 200, body: managed }]);
    const stubbed = globalThis.fetch;
    let release: () => void = () => {};
    const gate = new Promise<void>((r) => {
      release = r;
    });
    let n = 0;
    globalThis.fetch = (async (...args: Parameters<typeof fetch>) => {
      n += 1;
      if (n === 2) {
        await gate;
      }
      return stubbed(...args);
    }) as typeof fetch;
    const page = buildProjectDetailPage(signedInStore(), "p1", () => {}, 30);
    document.body.append(page);
    await wait(60);
    page.remove();
    release();
    await wait(60);
    expect(n).toBe(2);
    globalThis.fetch = stubbed;
  });
});
