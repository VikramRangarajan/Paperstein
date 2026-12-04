import { afterEach, describe, expect, mock, test } from "bun:test";
import { settle, signedInStore, stubRoutes } from "../test_support.ts";
import { buildKnowledgePage } from "./knowledge.ts";

afterEach(() => mock.restore());

const button = (page: HTMLElement, label: string) =>
  [...page.querySelectorAll("button")].find((b) => b.textContent === label) as HTMLButtonElement;

describe("knowledge page", () => {
  test("adds a paper by source reference", async () => {
    const { calls } = stubRoutes({
      "POST /api/teams/t1/knowledge/papers": () => ({
        status: 201,
        body: {
          node_id: "n",
          paper_id: "p",
          knowledge_base_id: "k",
          edge_count: 2,
          repo_url: null,
        },
      }),
    });
    const page = buildKnowledgePage(signedInStore(), "t1");
    const input = page.querySelector("input") as HTMLInputElement;
    input.value = " arXiv:1607.01759 ";
    button(page, "Add paper").dispatchEvent(new Event("click"));
    await settle();
    expect(JSON.parse(calls[0][1].body as string)).toEqual({ source_ref: "arXiv:1607.01759" });
    expect(page.textContent).toContain("Added paper (2 link(s)");
    expect(input.value).toBe("");
    expect(page.querySelector("a")?.getAttribute("href")).toBe("/teams/t1");
  });

  test("shows an error when adding fails", async () => {
    stubRoutes({
      "POST /api/teams/t1/knowledge/papers": () => ({ status: 403, body: { detail: "nope" } }),
    });
    const page = buildKnowledgePage(signedInStore(), "t1");
    button(page, "Add paper").dispatchEvent(new Event("click"));
    await settle();
    expect(page.querySelector(".error")?.textContent).toContain("Error 403");
  });

  test("searches and lists ranked results", async () => {
    const { calls } = stubRoutes({
      "POST /api/teams/t1/knowledge/search": () => ({
        status: 200,
        body: [
          { node_id: "n1", paper_id: "paper-a", score: 0.91234 },
          { node_id: "n2", paper_id: "paper-b", score: 0.2 },
        ],
      }),
    });
    const page = buildKnowledgePage(signedInStore(), "t1");
    (page.querySelectorAll("input")[1] as HTMLInputElement).value = "attention";
    button(page, "Search").dispatchEvent(new Event("click"));
    await settle();
    expect(JSON.parse(calls[0][1].body as string)).toEqual({ query: "attention" });
    const items = [...page.querySelectorAll("ol li")].map((li) => li.textContent);
    expect(items).toEqual(["paper-ascore 0.912", "paper-bscore 0.200"]);
  });

  test("shows an empty state and search errors", async () => {
    let reply = { status: 200, body: [] as unknown };
    stubRoutes({ "POST /api/teams/t1/knowledge/search": () => reply });
    const page = buildKnowledgePage(signedInStore(), "t1");
    button(page, "Search").dispatchEvent(new Event("click"));
    await settle();
    expect(page.querySelector(".empty")?.textContent).toContain("No matching");
    reply = { status: 422, body: { detail: "bad" } };
    button(page, "Search").dispatchEvent(new Event("click"));
    await settle();
    expect(page.querySelector(".error")?.textContent).toContain("Error 422");
  });
});
