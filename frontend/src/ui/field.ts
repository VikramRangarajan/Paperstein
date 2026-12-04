/**
 * Labelled text input helper for the demo panels.
 *
 * {@link field} returns the row element to drop into a panel and the `<input>`
 * so the view can read its value when the action runs. Keeping the input handle
 * separate avoids re-querying the DOM.
 */

import { el } from "./dom.ts";
import { runMutation, showStatus } from "./view.ts";

/** A built field: the row to render and the input to read. */
export interface Field {
  row: HTMLElement;
  input: HTMLInputElement;
}

/** Optional input attributes for {@link field}. */
export interface FieldOptions {
  type?: string;
  autocomplete?: string;
  required?: boolean;
}

/** Build a labelled `<input>` row with an optional placeholder/initial value. */
export function field(
  label: string,
  placeholder = "",
  value = "",
  options: FieldOptions = {},
): Field {
  const input = el("input", { type: options.type ?? "text", placeholder });
  if (options.autocomplete !== undefined) {
    input.setAttribute("autocomplete", options.autocomplete);
  }
  if (options.required === true) {
    input.required = true;
  }
  input.value = value;
  const row = el("label", { class: "field" }, [el("span", {}, [label]), input]);
  return { row, input };
}

/** Return the trimmed value, or `undefined` when the input is blank. */
export function optionalText(input: HTMLInputElement): string | undefined {
  const trimmed = input.value.trim();
  return trimmed.length === 0 ? undefined : trimmed;
}

/** Return the input's value with surrounding whitespace removed. */
export function trimmed(input: HTMLInputElement): string {
  return input.value.trim();
}

/** Options for {@link buildForm}. */
export interface FormOptions {
  submitLabel: string;
  /** Style the submit button as destructive. */
  danger?: boolean;
  /** When set, the first submit only arms the button, relabelled with this text. */
  confirmLabel?: string;
  /** The action. A returned string is shown as the success message. */
  onSubmit: () => Promise<string | undefined>;
  /** Called after a successful submit (after the success message is shown). */
  onDone?: () => void;
}

/**
 * Build a real `<form>` with a submit button, so Enter submits.
 *
 * While the request is pending the button is disabled. Success and error text
 * go to a live status region (`role="status"`, or `role="alert"` on error).
 * With `confirmLabel`, the first submit asks "Really …?" with a Cancel button
 * and only the second submit runs the action.
 */
export function buildForm(fields: HTMLElement[], options: FormOptions): HTMLFormElement {
  const status = el("div", { class: "output", role: "status", "aria-live": "polite" });
  const button = el("button", { type: "submit", class: options.danger ? "danger" : "" }, [
    options.submitLabel,
  ]);
  const cancel = el("button", { type: "button", class: "small" }, ["Cancel"]);
  cancel.hidden = true;
  const form = el("form", { class: "form" }, [
    ...fields,
    el("div", { class: "actions" }, [button, cancel]),
    status,
  ]);

  let armed = false;
  const disarm = (): void => {
    armed = false;
    cancel.hidden = true;
    button.textContent = options.submitLabel;
  };
  cancel.addEventListener("click", disarm);

  form.addEventListener("submit", (event) => {
    event.preventDefault();
    if (button.disabled) {
      return;
    }
    if (options.confirmLabel !== undefined && !armed) {
      armed = true;
      cancel.hidden = false;
      button.textContent = options.confirmLabel;
      return;
    }
    disarm();
    button.disabled = true;
    let message: string | undefined;
    void runMutation(
      status,
      async () => {
        message = await options.onSubmit();
      },
      () => {
        if (message !== undefined) {
          showStatus(status, message);
        }
        options.onDone?.();
      },
    ).then(() => {
      button.disabled = false;
      status.setAttribute("role", status.querySelector(".error") === null ? "status" : "alert");
    });
  });
  return form;
}
