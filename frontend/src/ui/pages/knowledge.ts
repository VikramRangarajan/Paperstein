/**
 * The team knowledge base page (`/teams/:id/knowledge`): add a paper by source
 * reference and semantically search the team's saved papers.
 */

import { api } from "../../api/client.ts";
import type { KnowledgeSearchResultResponse } from "../../api/types.ts";
import { clear, el, link } from "../dom.ts";
import { field } from "../field.ts";
import type { SessionStore } from "../session.ts";
import { runMutation, showError } from "../view.ts";

/** Add-paper card: POSTs a raw source reference. */
function buildAdd(session: SessionStore, teamId: string): HTMLElement {
  const status = el("div", { class: "output" });
  const source = field("Paper source", "arXiv:1607.01759 or a URL");
  const add = el("button", { type: "button" }, ["Add paper"]);
  add.addEventListener("click", () => {
    void runMutation(
      status,
      async () => {
        const added = await api.addKnowledgePaper(session.accessToken, teamId, {
          source_ref: source.input.value.trim(),
        });
        status.append(
          el("p", { class: "status" }, [
            `Added paper (${added.edge_count} link(s) to other papers).`,
          ]),
        );
      },
      () => {
        source.input.value = "";
      },
    );
  });
  return el("section", { class: "card" }, [el("h2", {}, ["Add a paper"]), source.row, add, status]);
}

/** Ranked search results. */
function renderResults(results: KnowledgeSearchResultResponse[]): HTMLElement {
  if (results.length === 0) {
    return el("p", { class: "empty" }, ["No matching papers. Nothing to dig up here yet."]);
  }
  return el(
    "ol",
    { class: "list" },
    results.map((r) =>
      el("li", {}, [
        el("span", {}, [r.paper_id]),
        el("span", { class: "muted" }, [`score ${r.score.toFixed(3)}`]),
      ]),
    ),
  );
}

/** Search card: POSTs the query and shows ranked results. */
function buildSearch(session: SessionStore, teamId: string): HTMLElement {
  const output = el("div", { class: "output" });
  const query = field("Search", "e.g. attention");
  const search = el("button", { type: "button" }, ["Search"]);
  search.addEventListener("click", () => {
    clear(output);
    void api
      .searchKnowledge(session.accessToken, teamId, query.input.value.trim())
      .then((results) => output.append(renderResults(results)))
      .catch((error: unknown) => showError(output, error));
  });
  return el("section", { class: "card" }, [el("h2", {}, ["Search"]), query.row, search, output]);
}

/** Build the knowledge base page for the given team id. */
export function buildKnowledgePage(session: SessionStore, teamId: string): HTMLElement {
  return el("section", { class: "page" }, [
    el("h1", {}, ["Knowledge base"]),
    el("p", {}, [link(`/teams/${teamId}`, "← Back to team")]),
    buildAdd(session, teamId),
    buildSearch(session, teamId),
  ]);
}
