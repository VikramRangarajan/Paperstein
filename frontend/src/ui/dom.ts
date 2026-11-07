/**
 * Tiny DOM construction helpers so the views stay readable without a framework.
 *
 * `el` builds an element with attributes and children in one call; `clear`
 * empties a node before a re-render. Deliberately minimal — this is a plain-TS
 * demo UI, not a component library.
 */

type Child = Node | string;

/** Create an element, apply attributes/props, and append children. */
export function el<K extends keyof HTMLElementTagNameMap>(
  tag: K,
  attrs: Record<string, string> = {},
  children: Child[] = [],
): HTMLElementTagNameMap[K] {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs)) {
    node.setAttribute(key, value);
  }
  for (const child of children) {
    node.append(typeof child === "string" ? document.createTextNode(child) : child);
  }
  return node;
}

/** Remove every child of `node` (used before re-rendering a region). */
export function clear(node: HTMLElement): void {
  node.replaceChildren();
}

/**
 * Render a value as formatted JSON inside a `<pre>` for quick inspection.
 *
 * The demo UI shows raw payloads so every route's output is visible; this is
 * the shared renderer for those blocks.
 */
export function jsonBlock(value: unknown): HTMLPreElement {
  return el("pre", { class: "json" }, [JSON.stringify(value, null, 2)]);
}
