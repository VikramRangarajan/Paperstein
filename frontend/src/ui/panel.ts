/**
 * A reusable "run an action and show the result" panel.
 *
 * Each backend route gets a small panel: some inputs, a run button, and an
 * output area. {@link runPanel} wires the button to an async action and renders
 * one of three states into the output — running, the JSON result, or an error
 * line (from {@link ApiError} or any thrown error). This keeps every view's
 * try/catch and loading handling identical and in one place.
 */

import { ApiError, describeDetail } from "../api/client.ts";
import { clear, el, jsonBlock } from "./dom.ts";

/** Turn any thrown value into a single-line message for the output area. */
export function errorMessage(error: unknown): string {
  if (error instanceof ApiError) {
    return `Error ${error.status}: ${describeDetail(error.detail)}`;
  }
  if (error instanceof Error) {
    return error.message;
  }
  return String(error);
}

/**
 * Run `action`, writing running/result/error states into `output`.
 *
 * Exported so views (and tests) can trigger a panel's action directly. The
 * promise resolves after the output has been rendered, so a caller can await
 * the settled UI.
 */
export async function runAction(
  output: HTMLElement,
  action: () => Promise<unknown>,
): Promise<void> {
  clear(output);
  output.append(el("p", { class: "status" }, ["Running…"]));
  try {
    const result = await action();
    clear(output);
    output.append(jsonBlock(result ?? "(no content)"));
  } catch (error) {
    clear(output);
    output.append(el("p", { class: "error" }, [errorMessage(error)]));
  }
}

/** A built panel: its root element and its output region. */
export interface Panel {
  root: HTMLElement;
  output: HTMLElement;
  run: () => Promise<void>;
}

/**
 * Build a titled panel whose button runs `action` and renders the outcome.
 *
 * `fields` are the input rows shown above the button (already-built elements,
 * e.g. labelled `<input>`s). The returned `run` triggers the action
 * programmatically, which the tests use.
 */
export function buildPanel(
  title: string,
  fields: HTMLElement[],
  buttonLabel: string,
  action: () => Promise<unknown>,
): Panel {
  const output = el("div", { class: "output" });
  const button = el("button", { type: "button" }, [buttonLabel]);
  const run = () => runAction(output, action);
  button.addEventListener("click", () => {
    void run();
  });

  const root = el("section", { class: "panel" }, [
    el("h2", {}, [title]),
    ...fields,
    button,
    output,
  ]);
  return { root, output, run };
}
