import { describe, test } from "bun:test";
import { createCytoscapeRenderer } from "./knowledge_graph.ts";

describe("cytoscape renderer", () => {
  test("renders, selects (headless)", async () => {
    const renderer = await createCytoscapeRenderer(true)(document.createElement("div"), () => {});
    const nodes = [
      { id: "a", label: "A" },
      { id: "b", label: "B" },
    ];
    const edges = [
      { id: "e1", source: "a", target: "b", relationship: "author" as const, weight: 0.5 },
    ];
    renderer.render(nodes, edges);
    renderer.select("a");
    renderer.select(null);
    // Re-rendering replaces the previous elements instead of duplicating ids.
    renderer.render(nodes, edges);
  });

  test("lays out a densely linked graph on a circle", async () => {
    const renderer = await createCytoscapeRenderer(true)(document.createElement("div"), () => {});
    const nodes = ["a", "b", "c"].map((id) => ({ id, label: id }));
    const pairs = [
      ["a", "b"],
      ["b", "c"],
      ["a", "c"],
    ];
    const edges = pairs.flatMap(([source, target]) =>
      (["author", "keyword"] as const).map((relationship) => ({
        id: `${source}${target}${relationship}`,
        source: source as string,
        target: target as string,
        relationship,
        weight: 0.5,
      })),
    );
    renderer.render(nodes, edges);
  });
});
