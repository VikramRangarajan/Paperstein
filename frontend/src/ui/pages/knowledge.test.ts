import { afterEach, describe, expect, mock, test } from "bun:test";
import type { KnowledgeGraphResponse } from "../../api/types.ts";
import type {
  GraphEdgeSpec,
  GraphNodeSpec,
  GraphRenderer,
  RendererFactory,
} from "../knowledge_graph.ts";
import { settle, signedInStore, stubRoutes, submitFormOf } from "../test_support.ts";
import { buildKnowledgePage } from "./knowledge.ts";

afterEach(() => mock.restore());

const button = (page: HTMLElement, label: string) =>
  [...page.querySelectorAll("button")].find((b) => b.textContent === label) as HTMLButtonElement;

const GRAPH: KnowledgeGraphResponse = {
  nodes: [
    {
      node_id: "n1",
      paper_id: "p1",
      source_ref: "arXiv:1607.01759",
      title: "Bag of Tricks",
      project_id: "proj-1",
    },
    {
      node_id: "n2",
      paper_id: "p2",
      source_ref: "https://example.com/paper",
      title: null,
      project_id: null,
    },
    { node_id: "n3", paper_id: "p3", source_ref: "not a link", title: "Lonely", project_id: null },
  ],
  edges: [
    { id: "e1", source: "n1", target: "n2", relationship: "semantic", weight: 0.8 },
    { id: "e2", source: "n2", target: "n1", relationship: "author", weight: null },
  ],
};

interface Fake {
  factory: RendererFactory;
  rendered: Array<{ nodes: GraphNodeSpec[]; edges: GraphEdgeSpec[] }>;
  selected: Array<string | null>;
  tap(id: string): void;
  created(): number;
}

function fakeRenderer(): Fake {
  let onSelect: (id: string) => void = () => {};
  let created = 0;
  const fake: Fake = {
    rendered: [],
    selected: [],
    tap: (id) => onSelect(id),
    created: () => created,
    factory: async (_container, cb) => {
      created += 1;
      onSelect = cb;
      const renderer: GraphRenderer = {
        render: (nodes, edges) => fake.rendered.push({ nodes, edges }),
        select: (id) => fake.selected.push(id),
      };
      return renderer;
    },
  };
  return fake;
}

const graphRoute = (graph: KnowledgeGraphResponse = GRAPH) => ({
  "GET /api/teams/t1/knowledge": () => ({ status: 200, body: graph }),
});

async function open(fake = fakeRenderer(), extra: Parameters<typeof stubRoutes>[0] = {}) {
  const { calls } = stubRoutes({ ...graphRoute(), ...extra });
  const page = buildKnowledgePage(signedInStore(), "t1", fake.factory);
  await settle();
  return { page, fake, calls };
}

describe("knowledge page", () => {
  test("draws the graph and lists papers with relationship counts", async () => {
    const { page, fake } = await open();
    expect(fake.rendered[0].nodes.map((n) => n.label)).toEqual([
      "Bag of Tricks",
      "example.com/paper",
      "Lonely",
    ]);
    expect(fake.rendered[0].edges).toHaveLength(2);
    const rows = [...page.querySelectorAll(".kb-papers button")].map((b) => b.textContent);
    expect(rows[0]).toBe("Bag of Tricks1 shared author · 1 similar content");
    expect(rows[2]).toBe("LonelyNo related papers");
    expect(page.querySelector(".kb-legend")?.textContent).toContain("Similar content");
    expect(page.textContent).toContain("Select a paper to see its details.");
    expect(page.textContent).not.toContain("n1");
  });

  test("selecting in the list updates the graph, details and project link", async () => {
    const { page, fake } = await open();
    (page.querySelector(".kb-papers button") as HTMLElement).click();
    expect(fake.selected).toEqual([null, "n1"]);
    const details = page.querySelector(".kb-details") as HTMLElement;
    expect(details.querySelector("h3")?.textContent).toBe("Bag of Tricks");
    expect(details.querySelector("a[target]")?.getAttribute("href")).toBe(
      "https://arxiv.org/abs/1607.01759",
    );
    expect(details.querySelector("a[data-link]")?.getAttribute("href")).toBe("/projects/proj-1");
    expect(details.textContent).toContain("Shared author");
    expect(details.textContent).toContain("Similar content");
    expect(page.querySelector(".kb-papers button")?.getAttribute("aria-pressed")).toBe("true");
    // Related papers are clickable and select that paper.
    (details.querySelector(".list button") as HTMLElement).click();
    expect(fake.selected).toEqual([null, "n1", "n2"]);
    expect(page.querySelector(".kb-details h3")?.textContent).toBe("https://example.com/paper");
  });

  test("tapping a graph node selects it without echoing back to the graph", async () => {
    const { page, fake } = await open();
    fake.tap("n3");
    expect(fake.selected).toEqual([null]);
    const details = page.querySelector(".kb-details") as HTMLElement;
    expect(details.textContent).toContain("Lonely");
    expect(details.textContent).toContain("No related papers yet.");
    expect(details.querySelector("a")).toBeNull();
    expect(details.querySelector("a[data-link]")).toBeNull();
    fake.tap("unknown");
    expect(details.textContent).toContain("Lonely");
    // A titled paper with a non-link source shows it as plain text; a titleless
    // URL paper shows its source once as the heading and again as a link.
    fake.tap("n2");
    expect(page.querySelector(".kb-details a[target]")?.getAttribute("href")).toBe(
      "https://example.com/paper",
    );
  });

  test("shows the empty state when there are no papers", async () => {
    const { page, fake } = await open(fakeRenderer(), graphRoute({ nodes: [], edges: [] }));
    expect(page.querySelector(".empty")?.textContent).toContain(
      "No papers in the knowledge base yet",
    );
    expect((page.querySelector(".kb-body") as HTMLElement).hidden).toBe(true);
    expect(fake.created()).toBe(0);
  });

  test("explains a 403 and surfaces other load errors", async () => {
    const forbidden = await open(fakeRenderer(), {
      "GET /api/teams/t1/knowledge": () => ({ status: 403, body: { detail: "no" } }),
    });
    expect(forbidden.page.querySelector(".error")?.textContent).toBe(
      "You're not a member of this team",
    );
    const broken = await open(fakeRenderer(), {
      "GET /api/teams/t1/knowledge": () => ({ status: 500, body: { detail: "boom" } }),
    });
    expect(broken.page.querySelector(".error")?.textContent).toContain("unreachable");
  });

  test("shows an error when the graph library fails to load", async () => {
    stubRoutes(graphRoute());
    const page = buildKnowledgePage(signedInStore(), "t1", () =>
      Promise.reject(new Error("chunk")),
    );
    await settle();
    expect(page.querySelector(".error")?.textContent).toBe("chunk");
    expect(page.querySelectorAll(".kb-papers button")).toHaveLength(3);
  });

  test("shows a loading line while the graph loads", () => {
    stubRoutes(graphRoute());
    const page = buildKnowledgePage(signedInStore(), "t1", fakeRenderer().factory);
    expect(page.textContent).toContain("Loading…");
  });

  test("adds a paper, reloads the graph once and selects the new node", async () => {
    const graphs = [
      GRAPH,
      { ...GRAPH, nodes: [...GRAPH.nodes, { ...GRAPH.nodes[2], node_id: "n4", title: "Fresh" }] },
    ];
    let loads = 0;
    const { page, fake, calls } = await open(fakeRenderer(), {
      "GET /api/teams/t1/knowledge": () => ({ status: 200, body: graphs[Math.min(loads++, 1)] }),
      "POST /api/teams/t1/knowledge/papers": () => ({
        status: 201,
        body: {
          node_id: "n4",
          paper_id: "p4",
          knowledge_base_id: "k",
          edge_count: 1,
          repo_url: null,
        },
      }),
    });
    const input = page.querySelectorAll("input")[1] as HTMLInputElement;
    const titleInput = page.querySelectorAll("input")[2] as HTMLInputElement;
    input.value = " arXiv:1607.01759 ";
    titleInput.value = " Bag of Tricks ";
    submitFormOf(button(page, "Add paper"));
    await settle();
    const post = calls.find(([, init]) => init.method === "POST");
    expect(JSON.parse(post?.[1].body as string)).toEqual({
      source_ref: "arXiv:1607.01759",
      title: "Bag of Tricks",
    });
    expect(titleInput.value).toBe("");
    expect(page.textContent).toContain("Added paper (1 link to other papers).");
    expect(input.value).toBe("");
    expect(fake.created()).toBe(1);
    expect(fake.rendered).toHaveLength(2);
    expect(fake.selected).toEqual([null, "n4"]);
    expect(page.querySelector(".kb-details h3")?.textContent).toBe("Fresh");
    expect(calls.filter(([, init]) => (init.method ?? "GET") === "GET")).toHaveLength(2);
    expect(page.querySelector("a")?.getAttribute("href")).toBe("/teams/t1");
  });

  test("pluralises links and shows an error when adding fails", async () => {
    const { page, calls } = await open(fakeRenderer(), {
      "POST /api/teams/t1/knowledge/papers": () => ({ status: 403, body: { detail: "nope" } }),
    });
    submitFormOf(button(page, "Add paper"));
    await settle();
    const post = calls.find(([, init]) => init.method === "POST");
    expect(JSON.parse(post?.[1].body as string)).toEqual({ source_ref: "" });
    expect(page.querySelector(".output .error")?.textContent).toContain("have access");
  });

  test("searches, shows names with percentages, and selects on click", async () => {
    const { page, fake, calls } = await open(fakeRenderer(), {
      "POST /api/teams/t1/knowledge/search": () => ({
        status: 200,
        body: [
          {
            node_id: "n1",
            paper_id: "p1",
            source_ref: "arXiv:1607.01759",
            title: "Bag of Tricks",
            score: 0.91234,
          },
          {
            node_id: "n2",
            paper_id: "p2",
            source_ref: "https://example.com/paper",
            title: null,
            score: 0.2,
          },
          { node_id: "n3", paper_id: "p3", source_ref: "x", title: " ", score: 0 },
        ],
      }),
    });
    (page.querySelectorAll("input")[0] as HTMLInputElement).value = "attention";
    button(page, "Search").dispatchEvent(new Event("click"));
    await settle();
    const post = calls.find(([url]) => url.endsWith("/search"));
    expect(JSON.parse(post?.[1].body as string)).toEqual({ query: "attention" });
    const items = [...page.querySelectorAll("ol li")].map((li) => li.textContent);
    expect(items).toEqual([
      "Bag of Tricks91% match",
      "https://example.com/paper20% match",
      "x0% match",
    ]);
    (page.querySelector("ol button") as HTMLElement).click();
    expect(fake.selected).toEqual([null, "n1"]);
  });

  test("shows an empty state and search errors", async () => {
    let reply = { status: 200, body: [] as unknown };
    const { page } = await open(fakeRenderer(), {
      "POST /api/teams/t1/knowledge/search": () => reply,
    });
    button(page, "Search").dispatchEvent(new Event("click"));
    await settle();
    expect(page.querySelector(".output .empty")?.textContent).toContain("No matching");
    reply = { status: 422, body: { detail: "bad" } };
    button(page, "Search").dispatchEvent(new Event("click"));
    await settle();
    expect(page.querySelector(".output .error")?.textContent).toContain("bad");
  });
});
