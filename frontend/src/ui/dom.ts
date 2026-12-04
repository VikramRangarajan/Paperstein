/**
 * Tiny DOM construction helpers so the views stay readable without a framework.
 *
 * `el` builds an element with attributes and children in one call; `clear`
 * empties a node before a re-render. Deliberately minimal — this is a plain-TS
 * demo UI, not a component library.
 */

import { externalHref } from "./format.ts";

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
 * Build an in-app navigation anchor (`<a data-link href="/...">`).
 *
 * The `data-link` marker is what the router's delegated click handler looks for
 * to intercept the click and navigate without a reload. `href` must be an
 * app-relative path (starting with `/`). The label is set as text, never HTML.
 */
export function link(
  href: string,
  label: string,
  attrs: Record<string, string> = {},
): HTMLAnchorElement {
  const anchor = el("a", { ...attrs, href, "data-link": "" }, [label]);
  return anchor;
}

/** An option for a {@link select} dropdown: a value and its visible label. */
export interface Option {
  value: string;
  label: string;
}

/**
 * Build a `<select>` from options, with an optional leading placeholder.
 *
 * The placeholder is a disabled, selected, empty-value option (e.g. "Choose a
 * team…") so a dropdown can start unselected. Returns the element; read
 * `select.value` to get the current choice.
 */
export function select(options: Option[], placeholder?: string): HTMLSelectElement {
  const node = document.createElement("select");
  if (placeholder !== undefined) {
    const head = document.createElement("option");
    head.value = "";
    head.textContent = placeholder;
    head.disabled = true;
    head.selected = true;
    node.append(head);
  }
  for (const option of options) {
    const opt = document.createElement("option");
    opt.value = option.value;
    opt.textContent = option.label;
    node.append(opt);
  }
  return node;
}

/**
 * Show `ref` as a new-tab link when it resolves to a safe URL (see
 * {@link externalHref}), otherwise as plain text. Always set via textContent.
 */
export function externalLink(ref: string): HTMLElement {
  const href = externalHref(ref);
  if (href === null) {
    return el("span", {}, [ref]);
  }
  return el("a", { href, target: "_blank", rel: "noopener noreferrer" }, [ref]);
}
