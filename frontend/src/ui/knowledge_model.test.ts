import { describe, expect, test } from "bun:test";
import type { KnowledgeNodeResponse } from "../api/types.ts";
import {
  edgeWidth,
  indexGraph,
  labelStyle,
  nodeLabel,
  paperName,
  relatedSummary,
  shortRef,
} from "./knowledge_model.ts";

const node = (id: string, title: string | null, ref = `arXiv:${id}`): KnowledgeNodeResponse => ({
  node_id: id,
  paper_id: `p-${id}`,
  source_ref: ref,
  title,
  project_id: null,
});

describe("knowledge model", () => {
  test("shortRef shortens arXiv ids, arXiv URLs and long references", () => {
    expect(shortRef("1607.01759")).toBe("arXiv:1607.01759");
    expect(shortRef("https://arxiv.org/abs/1607.01759")).toBe("arXiv:1607.01759");
    expect(shortRef("https://arxiv.org/pdf/1607.01759.pdf")).toBe("arXiv:1607.01759");
    expect(shortRef("arXiv:1607.01759")).toBe("arXiv:1607.01759");
    expect(shortRef("https://example.com/a/very/long/path/to/a/paper.html")).toBe(
      "example.com/a/very/long/path/…",
    );
  });

  test("labels prefer the title and fall back to the source", () => {
    expect(nodeLabel(node("a", "Attention"))).toBe("Attention");
    expect(nodeLabel(node("a", "x".repeat(40)))).toHaveLength(30);
    expect(nodeLabel(node("a", " ", "1607.01759"))).toBe("arXiv:1607.01759");
    expect(nodeLabel(node("a", null, "1607.01759"))).toBe("arXiv:1607.01759");
    expect(paperName(node("a", "Attention"))).toBe("Attention");
    expect(paperName(node("a", null))).toBe("arXiv:a");
  });

  test("shortRef finds an arXiv id anywhere in the reference", () => {
    expect(shortRef("see arXiv:1607.01759v2 (fastText)")).toBe("arXiv:1607.01759v2");
    expect(nodeLabel(node("a", null, "https://example.com/p/2101.00001"))).toBe("arXiv:2101.00001");
  });

  test("labelStyle shrinks labels in narrow containers", () => {
    expect(labelStyle(390)).toEqual({ fontSize: 9, maxWidth: 70 });
    expect(labelStyle(900)).toEqual({ fontSize: 10, maxWidth: 120 });
  });

  test("relatedSummary omits zero counts", () => {
    expect(relatedSummary({ author: [], keyword: [1, 2], semantic: [1] })).toBe(
      "2 shared keywords · 1 similar content",
    );
    expect(relatedSummary({ author: [], keyword: [], semantic: [] })).toBe("No related papers");
  });

  test("edgeWidth scales with weight and clamps", () => {
    expect(edgeWidth(null)).toBe(2);
    expect(edgeWidth(0)).toBe(1);
    expect(edgeWidth(0.5)).toBe(3.5);
    expect(edgeWidth(5)).toBe(6);
    expect(edgeWidth(-1)).toBe(1);
  });

  test("indexGraph groups neighbours both ways and drops dangling edges", () => {
    const graph = indexGraph({
      nodes: [node("a", null), node("b", null), node("c", null)],
      edges: [
        { id: "1", source: "a", target: "b", relationship: "author", weight: null },
        { id: "2", source: "c", target: "a", relationship: "semantic", weight: 0.9 },
        { id: "3", source: "a", target: "zzz", relationship: "keyword", weight: 0.1 },
        { id: "4", source: "b", target: "c", relationship: "keyword", weight: 0.1 },
      ],
    });
    expect(graph.edges).toHaveLength(3);
    const a = graph.neighbours("a");
    expect(a.author.map((n) => n.node.node_id)).toEqual(["b"]);
    expect(a.semantic.map((n) => n.node.node_id)).toEqual(["c"]);
    expect(a.keyword).toEqual([]);
  });
});
