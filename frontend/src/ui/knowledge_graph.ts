/**
 * The only module that touches cytoscape. The page talks to a narrow
 * {@link GraphRenderer}; cytoscape itself is loaded with a dynamic `import()` so
 * it lands in its own chunk instead of the main bundle.
 */

import type { KnowledgeRelationship } from "../api/types.ts";
import { edgeWidth, labelStyle, RELATIONSHIPS } from "./knowledge_model.ts";

/** A node to draw. */
export interface GraphNodeSpec {
  id: string;
  label: string;
}

/** An edge to draw. */
export interface GraphEdgeSpec {
  id: string;
  source: string;
  target: string;
  relationship: KnowledgeRelationship;
  weight: number | null;
}

/** What the page needs from a graph drawing. */
export interface GraphRenderer {
  /** Replace the drawing with these nodes and edges. */
  render(nodes: GraphNodeSpec[], edges: GraphEdgeSpec[]): void;
  /** Highlight one node (or none) without firing `onSelect`. */
  select(nodeId: string | null): void;
}

/** Builds a renderer inside `container`; `onSelect` fires when the user taps a node. */
export type RendererFactory = (
  container: HTMLElement,
  onSelect: (nodeId: string) => void,
) => Promise<GraphRenderer>;

/** Resolve a theme colour from the page's CSS custom properties. */
function themeColour(name: string, fallback: string): string {
  return getComputedStyle(document.documentElement).getPropertyValue(name).trim() || fallback;
}

/** Create the cytoscape-backed renderer. `headless` skips canvas drawing (tests). */
export function createCytoscapeRenderer(headless = false): RendererFactory {
  return async (container, onSelect) => {
    const { default: cytoscape } = await import("cytoscape");
    const sizing = () => labelStyle(container.clientWidth);
    const colour = (name: string, fallback: string) => themeColour(name, fallback);
    const cy = cytoscape({
      container: headless ? undefined : container,
      headless,
      userZoomingEnabled: true,
      minZoom: 0.3,
      maxZoom: 3,
      style: [
        {
          selector: "node",
          style: {
            label: "data(label)",
            color: colour("--text", "#dde7df"),
            "font-size": sizing().fontSize,
            "text-valign": "bottom",
            "text-margin-y": 5,
            "text-wrap": "ellipsis",
            "text-max-width": `${sizing().maxWidth}px`,
            "text-outline-color": colour("--bg", "#0a0e0c"),
            "text-outline-width": 2,
            "background-color": colour("--surface-2", "#1c2621"),
            "border-width": 2,
            "border-color": colour("--accent-dim", "#4a9a12"),
            width: 22,
            height: 22,
          },
        },
        {
          selector: "node:selected",
          style: {
            "background-color": colour("--accent", "#7fff00"),
            "border-color": colour("--pumpkin", "#ff9a2e"),
            "border-width": 4,
            width: 28,
            height: 28,
          },
        },
        {
          selector: "edge",
          style: {
            width: "data(width)",
            "curve-style": "bezier",
            opacity: 0.85,
          },
        },
        ...RELATIONSHIPS.map(({ kind, cssVar, fallback }, index) => ({
          selector: `edge[relationship = "${kind}"]`,
          style: {
            "line-color": colour(cssVar, fallback),
            "line-style": (["solid", "dashed", "dotted"] as const)[index],
          },
        })),
      ],
    });
    cy.on("tap", "node", (event) => onSelect(event.target.id()));
    return {
      render(nodes, edges) {
        cy.elements().remove();
        cy.add([
          ...nodes.map((n) => ({ group: "nodes" as const, data: { ...n } })),
          ...edges.map((e) => ({
            group: "edges" as const,
            data: { ...e, width: edgeWidth(e.weight) },
          })),
        ]);
        const { fontSize, maxWidth } = sizing();
        cy.nodes().style({ "font-size": fontSize, "text-max-width": `${maxWidth}px` });
        // A graph where nearly every pair is linked collapses into a blob under cose, so
        // spread dense graphs on a circle.
        const dense = edges.length > nodes.length * 1.5;
        cy.layout(
          dense
            ? { name: "circle", animate: false, fit: true, padding: 60 }
            : {
                name: "cose",
                animate: false,
                fit: true,
                padding: 40,
                nodeRepulsion: () => 90000,
                idealEdgeLength: () => 130,
                nodeOverlap: 30,
                numIter: 2000,
                randomize: true,
              },
        ).run();
      },
      select(nodeId) {
        cy.elements().unselect();
        if (nodeId !== null) {
          const node = cy.getElementById(nodeId);
          node.select();
          cy.animate({ center: { eles: node }, duration: 200 });
        }
      },
    };
  };
}
