/**
 * The team knowledge base page (`/teams/:id/knowledge`): the team's papers as a
 * graph plus an accessible list, semantic search, and an add-paper form.
 */

import { ApiError, api } from "../../api/client.ts";
import type {
  KnowledgeGraphResponse,
  KnowledgeRelationship,
  KnowledgeSearchResultResponse,
} from "../../api/types.ts";
import { clear, el, externalLink, link } from "../dom.ts";
import { field } from "../field.ts";
import {
  createCytoscapeRenderer,
  type GraphRenderer,
  type RendererFactory,
} from "../knowledge_graph.ts";
import {
  indexGraph,
  type KnowledgeIndex,
  nodeLabel,
  paperName,
  RELATIONSHIPS,
} from "../knowledge_model.ts";
import type { SessionStore } from "../session.ts";
import { errorMessage, runMutation, showError } from "../view.ts";

/** Everything the page's sections need to share: data, selection and the renderer. */
interface GraphState {
  index: KnowledgeIndex;
  selected: string | null;
  renderer: GraphRenderer | null;
  select(nodeId: string | null, fromGraph?: boolean): void;
  reload(selectId?: string): Promise<void>;
}

function relLabel(kind: KnowledgeRelationship): string {
  return (RELATIONSHIPS.find((r) => r.kind === kind) ?? RELATIONSHIPS[0]).label;
}

function pluralLinks(count: number): string {
  return `${count} link${count === 1 ? "" : "s"}`;
}

/** Colour/line-style key for the three relationship kinds. */
function buildLegend(): HTMLElement {
  return el(
    "ul",
    { class: "kb-legend", "aria-label": "Edge legend" },
    RELATIONSHIPS.map((r) =>
      el("li", {}, [
        el("span", { class: `kb-swatch kb-${r.kind}`, "aria-hidden": "true" }),
        r.label,
      ]),
    ),
  );
}

/** Details panel for the selected paper. */
function renderDetails(state: GraphState): HTMLElement {
  const panel = el("div", { class: "kb-details", "aria-live": "polite" });
  const node = state.selected === null ? undefined : state.index.byId.get(state.selected);
  if (node === undefined) {
    panel.append(el("p", { class: "muted" }, ["Select a paper to see its details."]));
    return panel;
  }
  panel.append(el("h3", {}, [paperName(node)]));
  if (node.title !== null) {
    panel.append(el("p", { class: "muted" }, [externalLink(node.source_ref)]));
  } else {
    panel.append(el("p", { class: "muted" }, ["Source: ", externalLink(node.source_ref)]));
  }
  if (node.project_id !== null) {
    panel.append(el("p", {}, [link(`/projects/${node.project_id}`, "View project")]));
  }
  const grouped = state.index.neighbours(node.node_id);
  let related = 0;
  for (const { kind } of RELATIONSHIPS) {
    if (grouped[kind].length === 0) {
      continue;
    }
    related += grouped[kind].length;
    panel.append(
      el("h4", {}, [relLabel(kind)]),
      el(
        "ul",
        { class: "list" },
        grouped[kind].map((n) => {
          const open = el("button", { type: "button", class: "small" }, [paperName(n.node)]);
          open.addEventListener("click", () => state.select(n.node.node_id));
          return el("li", {}, [open]);
        }),
      ),
    );
  }
  if (related === 0) {
    panel.append(el("p", { class: "muted" }, ["No related papers yet."]));
  }
  return panel;
}

/** Accessible list of every paper with its relationship counts. */
function renderPaperList(state: GraphState): HTMLElement {
  return el(
    "ul",
    { class: "list kb-papers" },
    state.index.nodes.map((node) => {
      const grouped = state.index.neighbours(node.node_id);
      const counts = RELATIONSHIPS.map((r) => `${r.kind} ${grouped[r.kind].length}`).join(" · ");
      const pick = el(
        "button",
        {
          type: "button",
          class: "kb-paper",
          "data-node": node.node_id,
          "aria-pressed": String(node.node_id === state.selected),
        },
        [
          el("span", { class: "kb-paper-name" }, [paperName(node)]),
          el("span", { class: "muted" }, [counts]),
        ],
      );
      pick.addEventListener("click", () => state.select(node.node_id));
      return el("li", {}, [pick]);
    }),
  );
}

/** Graph card: legend, canvas, details panel and the paper list. */
function buildGraphCard(session: SessionStore, teamId: string, factory: RendererFactory) {
  const status = el("div", { class: "output" });
  const body = el("div", { class: "kb-body" });
  const canvas = el("div", {
    class: "kb-canvas",
    role: "img",
    "aria-label": "Graph of papers and how they relate. The same papers are listed below.",
  });
  const detailsSlot = el("div", {});
  const listSlot = el("div", {});
  const state: GraphState = {
    index: indexGraph({ nodes: [], edges: [] }),
    selected: null,
    renderer: null,
    select(nodeId, fromGraph = false) {
      if (nodeId !== null && !state.index.byId.has(nodeId)) {
        return;
      }
      state.selected = nodeId;
      if (!fromGraph) {
        state.renderer?.select(nodeId);
      }
      detailsSlot.replaceChildren(renderDetails(state));
      listSlot.replaceChildren(renderPaperList(state));
    },
    async reload(selectId) {
      clear(status);
      status.append(el("p", { class: "status" }, ["Loading…"]));
      let graph: KnowledgeGraphResponse;
      try {
        graph = await api.getKnowledgeGraph(session.accessToken, teamId);
      } catch (error) {
        clear(status);
        body.hidden = true;
        if (error instanceof ApiError && error.status === 403) {
          status.append(el("p", { class: "error" }, ["You're not a member of this team"]));
        } else {
          status.append(el("p", { class: "error" }, [errorMessage(error)]));
        }
        return;
      }
      clear(status);
      state.index = indexGraph(graph);
      state.selected = null;
      if (graph.nodes.length === 0) {
        body.hidden = true;
        status.append(
          el("p", { class: "empty" }, [
            "No papers in the knowledge base yet — add one below or from a public project on Home.",
          ]),
        );
        return;
      }
      body.hidden = false;
      try {
        state.renderer ??= await factory(canvas, (id) => state.select(id, true));
      } catch (error) {
        showError(status, error);
        state.select(null);
        return;
      }
      state.renderer.render(
        state.index.nodes.map((n) => ({ id: n.node_id, label: nodeLabel(n) })),
        state.index.edges,
      );
      state.select(selectId ?? null);
    },
  };
  body.hidden = true;
  body.append(
    buildLegend(),
    el("div", { class: "kb-layout" }, [canvas, detailsSlot]),
    el("h3", {}, ["All papers"]),
    listSlot,
  );
  detailsSlot.append(renderDetails(state));
  const card = el("section", { class: "card" }, [el("h2", {}, ["Graph"]), status, body]);
  return { card, state };
}

/** Add-paper card: POSTs a raw source reference, then reloads the graph. */
function buildAdd(session: SessionStore, teamId: string, state: GraphState): HTMLElement {
  const status = el("div", { class: "output" });
  const source = field("Paper source", "arXiv:1607.01759 or a URL");
  const add = el("button", { type: "button" }, ["Add paper"]);
  add.addEventListener("click", () => {
    let addedId = "";
    void runMutation(
      status,
      async () => {
        const added = await api.addKnowledgePaper(session.accessToken, teamId, {
          source_ref: source.input.value.trim(),
        });
        addedId = added.node_id;
        status.append(
          el("p", { class: "status" }, [
            `Added paper (${pluralLinks(added.edge_count)} to other papers).`,
          ]),
        );
      },
      () => {
        source.input.value = "";
        void state.reload(addedId);
      },
    );
  });
  return el("section", { class: "card" }, [el("h2", {}, ["Add a paper"]), source.row, add, status]);
}

/** Ranked search results; clicking one selects it in the graph and list. */
function renderResults(results: KnowledgeSearchResultResponse[], state: GraphState): HTMLElement {
  if (results.length === 0) {
    return el("p", { class: "empty" }, ["No matching papers. Nothing to dig up here yet."]);
  }
  return el(
    "ol",
    { class: "list" },
    results.map((r) => {
      const pick = el("button", { type: "button", class: "small" }, [
        r.title !== null && r.title.trim() !== "" ? r.title : r.source_ref,
      ]);
      pick.addEventListener("click", () => state.select(r.node_id));
      return el("li", {}, [
        pick,
        el("span", { class: "muted" }, [`${Math.round(r.score * 100)}% match`]),
      ]);
    }),
  );
}

/** Search card: POSTs the query and shows ranked results. */
function buildSearch(session: SessionStore, teamId: string, state: GraphState): HTMLElement {
  const output = el("div", { class: "output" });
  const query = field("Search", "e.g. attention");
  const search = el("button", { type: "button" }, ["Search"]);
  search.addEventListener("click", () => {
    clear(output);
    void api
      .searchKnowledge(session.accessToken, teamId, query.input.value.trim())
      .then((results) => output.append(renderResults(results, state)))
      .catch((error: unknown) => showError(output, error));
  });
  return el("section", { class: "card" }, [el("h2", {}, ["Search"]), query.row, search, output]);
}

/** Build the knowledge base page for the given team id. */
export function buildKnowledgePage(
  session: SessionStore,
  teamId: string,
  factory: RendererFactory = createCytoscapeRenderer(),
): HTMLElement {
  const { card, state } = buildGraphCard(session, teamId, factory);
  void state.reload();
  return el("section", { class: "page" }, [
    el("h1", {}, ["Knowledge base"]),
    el("p", {}, [link(`/teams/${teamId}`, "← Back to team")]),
    card,
    buildSearch(session, teamId, state),
    buildAdd(session, teamId, state),
  ]);
}
