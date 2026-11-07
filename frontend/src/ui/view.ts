/**
 * Shared rendering helpers for pages: error formatting and an async region that
 * shows loading → content, or an error line.
 *
 * Security: every message rendered here goes through `textContent` (via `el`),
 * so backend-provided error details and any other strings can never inject
 * markup.
 */

import { ApiError, describeDetail } from "../api/client.ts";
import { clear, el } from "./dom.ts";

/** Turn any thrown value into a single-line message for display. */
export function errorMessage(error: unknown): string {
  if (error instanceof ApiError) {
    return `Error ${error.status}: ${describeDetail(error.detail)}`;
  }
  if (error instanceof Error) {
    return error.message;
  }
  return String(error);
}

/** Render an error line into `container`. */
export function showError(container: HTMLElement, error: unknown): void {
  container.append(el("p", { class: "error" }, [errorMessage(error)]));
}

/** Render a transient status line into `container`. */
export function showStatus(container: HTMLElement, message: string): void {
  container.append(el("p", { class: "status" }, [message]));
}

/**
 * Fill `region` with the result of `load`, showing a loading line first and an
 * error line on failure.
 *
 * `render` builds the DOM from the loaded value. The returned promise resolves
 * once the region has been populated (so tests can await a settled view).
 */
export async function loadInto<T>(
  region: HTMLElement,
  load: () => Promise<T>,
  render: (value: T) => Node,
): Promise<void> {
  clear(region);
  showStatus(region, "Loading…");
  try {
    const value = await load();
    clear(region);
    region.append(render(value));
  } catch (error) {
    clear(region);
    showError(region, error);
  }
}

/**
 * Run an async `action` (a mutation), then on success call `onSuccess`.
 *
 * Writes an error line into `status` on failure. Used by forms/buttons so every
 * mutation handles its own error display uniformly.
 */
export async function runMutation(
  status: HTMLElement,
  action: () => Promise<void>,
  onSuccess?: () => void,
): Promise<void> {
  clear(status);
  try {
    await action();
    onSuccess?.();
  } catch (error) {
    showError(status, error);
  }
}
