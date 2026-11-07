/**
 * Labelled text input helper for the demo panels.
 *
 * {@link field} returns the row element to drop into a panel and the `<input>`
 * so the view can read its value when the action runs. Keeping the input handle
 * separate avoids re-querying the DOM.
 */

import { el } from "./dom.ts";

/** A built field: the row to render and the input to read. */
export interface Field {
  row: HTMLElement;
  input: HTMLInputElement;
}

/** Build a labelled `<input>` row with an optional placeholder/initial value. */
export function field(label: string, placeholder = "", value = ""): Field {
  const input = el("input", { type: "text", placeholder });
  input.value = value;
  const row = el("label", { class: "field" }, [el("span", {}, [label]), input]);
  return { row, input };
}

/** Parse an input's value as an integer, or `undefined` when blank/invalid. */
export function optionalInt(input: HTMLInputElement): number | undefined {
  const trimmed = input.value.trim();
  if (trimmed.length === 0) {
    return undefined;
  }
  const parsed = Number.parseInt(trimmed, 10);
  return Number.isNaN(parsed) ? undefined : parsed;
}

/** Return the trimmed value, or `undefined` when the input is blank. */
export function optionalText(input: HTMLInputElement): string | undefined {
  const trimmed = input.value.trim();
  return trimmed.length === 0 ? undefined : trimmed;
}
