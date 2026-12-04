import { afterEach, describe, expect, mock, test } from "bun:test";
import { settle, signedInStore, stubRoutes } from "../test_support.ts";
import { buildKnowledgeIndexPage } from "./knowledge_index.ts";

function stubTeams(status: number, body: unknown) {
  return stubRoutes({ "GET /api/me/teams": () => ({ status, body }) });
}

afterEach(() => mock.restore());

describe("knowledge index page", () => {
  test("one team redirects straight to its knowledge base", async () => {
    stubTeams(200, [{ team_id: "t1", team_name: "Solo", role: "leader" }]);
    const replaced: string[] = [];
    const page = buildKnowledgeIndexPage(signedInStore(), (p) => replaced.push(p));
    await settle();
    expect(replaced).toEqual(["/teams/t1/knowledge"]);
    expect(page.textContent).toContain("Opening");
    expect(document.title).toBe("Knowledge base · Paperstein");
  });

  test("several teams are listed with role badges", async () => {
    stubTeams(200, [
      { team_id: "t1", team_name: "Vision Lab", role: "leader" },
      { team_id: "t2", team_name: "NLP Group", role: "member" },
    ]);
    const replaced: string[] = [];
    const page = buildKnowledgeIndexPage(signedInStore(), (p) => replaced.push(p));
    await settle();
    expect(replaced).toEqual([]);
    expect(page.querySelector("h2")?.textContent).toBe("Choose a team's knowledge base");
    const links = [...page.querySelectorAll("li a")].map((a) => [
      a.textContent,
      a.getAttribute("href"),
    ]);
    expect(links).toEqual([
      ["Vision Lab", "/teams/t1/knowledge"],
      ["NLP Group", "/teams/t2/knowledge"],
    ]);
    expect([...page.querySelectorAll(".badge")].map((b) => b.textContent)).toEqual([
      "leader",
      "member",
    ]);
  });

  test("no teams shows an empty state linking to Account", async () => {
    stubTeams(200, []);
    const page = buildKnowledgeIndexPage(signedInStore(), () => {});
    await settle();
    expect(page.textContent).toContain("Join or create a team to start a knowledge base");
    expect(page.querySelector("a")?.getAttribute("href")).toBe("/account");
  });

  test("a failure shows the friendly error", async () => {
    stubTeams(500, { detail: "boom" });
    const page = buildKnowledgeIndexPage(signedInStore(), () => {});
    await settle();
    expect(page.querySelector(".error")?.textContent).toContain("unreachable");
  });
});
