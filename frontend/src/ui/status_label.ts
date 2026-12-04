/**
 * Themed status vocabulary: a visual layer over the real status values.
 * The real value always stays visible; the flavour text is appended to it.
 */

import { el } from "./dom.ts";

const FLAVOUR: Record<string, string> = {
  submitted: "in the morgue queue",
  running: "on the slab",
  completed: "It's alive!",
  failed: "flatlined",
  rejected: "too big to raise",
};

/** Badge text such as "running · on the slab"; unknown statuses are returned unchanged. */
export function statusLabel(status: string): string {
  const flavour = FLAVOUR[status];
  return flavour === undefined ? status : `${status} · ${flavour}`;
}

/** CSS class for a status; unknown statuses get a neutral class. */
export function statusClass(status: string): string {
  return status in FLAVOUR ? `badge status-${status}` : "badge status-unknown";
}

/** A status badge element showing the themed label. */
export function statusBadge(status: string): HTMLElement {
  return el("span", { class: statusClass(status) }, [statusLabel(status)]);
}
