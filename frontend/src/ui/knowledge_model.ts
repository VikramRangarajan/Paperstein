/**
 * Pure helpers for the knowledge graph page: labels, edge styling inputs and
 * the per-paper neighbour index. No DOM and no cytoscape, so they are trivial
 * to test.
 */

import type {
  KnowledgeEdgeResponse,
  KnowledgeGraphResponse,
  KnowledgeNodeResponse,
  KnowledgeRelationship,
} from "../api/types.ts";

/** Relationship kinds in display order, with the CSS variable that colours each. */
export const RELATIONSHIPS: ReadonlyArray<{
  kind: KnowledgeRelationship;
  label: string;
  cssVar: string;
  fallback: string;
}> = [
  { kind: "author", label: "Shared author", cssVar: "--rel-author", fallback: "#ff9a2e" },
  { kind: "keyword", label: "Shared keywords", cssVar: "--rel-keyword", fallback: "#6fb1ff" },
  { kind: "semantic", label: "Similar content", cssVar: "--rel-semantic", fallback: "#7fff00" },
];

const MAX_LABEL = 30;

function truncate(text: string): string {
  return text.length > MAX_LABEL ? `${text.slice(0, MAX_LABEL - 1)}…` : text;
}

/** A short form of a source reference: arXiv ids stay as `arXiv:<id>`, URLs lose their scheme. */
export function shortRef(ref: string): string {
  const trimmed = ref.trim();
  const arxivUrl = /^https?:\/\/(?:www\.)?arxiv\.org\/(?:abs|pdf)\/([^\s?#]+?)(?:\.pdf)?$/i.exec(
    trimmed,
  );
  if (arxivUrl !== null) {
    return `arXiv:${arxivUrl[1]}`;
  }
  if (/^\d{4}\.\d{4,5}(?:v\d+)?$/.test(trimmed)) {
    return `arXiv:${trimmed}`;
  }
  return truncate(trimmed.replace(/^https?:\/\//i, ""));
}

/** Full display name of a paper: its title, else its source reference. */
export function paperName(node: KnowledgeNodeResponse): string {
  return node.title !== null && node.title.trim() !== "" ? node.title : node.source_ref;
}

/** Compact graph/list label: the title, else a shortened source reference. */
export function nodeLabel(node: KnowledgeNodeResponse): string {
  return node.title !== null && node.title.trim() !== ""
    ? truncate(node.title.trim())
    : shortRef(node.source_ref);
}

/** Edge line width: 2px when unweighted, otherwise 1–6px scaled by weight in [0, 1]. */
export function edgeWidth(weight: number | null): number {
  if (weight === null) {
    return 2;
  }
  return 1 + 5 * Math.min(1, Math.max(0, weight));
}

/** One neighbouring paper and the relationship that links it. */
export interface Neighbour {
  node: KnowledgeNodeResponse;
  weight: number | null;
}

/** Index of papers and their neighbours, grouped by relationship. */
export interface KnowledgeIndex {
  nodes: KnowledgeNodeResponse[];
  byId: Map<string, KnowledgeNodeResponse>;
  edges: KnowledgeEdgeResponse[];
  neighbours(nodeId: string): Record<KnowledgeRelationship, Neighbour[]>;
}

/** Build the lookup index; edges that point at unknown nodes are dropped. */
export function indexGraph(graph: KnowledgeGraphResponse): KnowledgeIndex {
  const byId = new Map(graph.nodes.map((n) => [n.node_id, n]));
  const edges = graph.edges.filter((e) => byId.has(e.source) && byId.has(e.target));
  return {
    nodes: graph.nodes,
    byId,
    edges,
    neighbours(nodeId) {
      const grouped: Record<KnowledgeRelationship, Neighbour[]> = {
        author: [],
        keyword: [],
        semantic: [],
      };
      for (const edge of edges) {
        const otherId =
          edge.source === nodeId ? edge.target : edge.target === nodeId ? edge.source : null;
        const other = otherId === null ? undefined : byId.get(otherId);
        if (other !== undefined) {
          grouped[edge.relationship].push({ node: other, weight: edge.weight });
        }
      }
      return grouped;
    },
  };
}
