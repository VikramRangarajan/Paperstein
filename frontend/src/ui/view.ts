/**
 * Shared rendering helpers for pages: error formatting and an async region that
 * shows loading → content, or an error line.
 *
 * Security: every message rendered here goes through `textContent` (via `el`),
 * so backend-provided error details and any other strings can never inject
 * markup.
 */

import { ApiError, describeDetail, NETWORK_ERROR_STATUS } from "../api/client.ts";
import { clear, el } from "./dom.ts";

/** Friendly copy for each failure class. */
export const UNREACHABLE_MESSAGE = "The lab is unreachable right now. Try again in a moment.";
export const FORBIDDEN_MESSAGE = "You don't have access to this.";
export const NOT_FOUND_MESSAGE = "That page doesn't exist.";

/** Set the document title to `<title> · Paperstein` (or just the app name). */
export function setTitle(title?: string): void {
  document.title = title ? `${title} · Paperstein` : "Paperstein";
}

/** Turn any thrown value into a single-line, user-friendly message. */
export function errorMessage(error: unknown): string {
  if (error instanceof ApiError) {
    const { status, detail } = error;
    if (status === 503 && typeof detail === "string") {
      // A 503 that carries a reason (e.g. submissions disabled) is shown as-is.
      return describeDetail(detail);
    }
    if (status === NETWORK_ERROR_STATUS || status >= 500) {
      return UNREACHABLE_MESSAGE;
    }
    if (status === 403) {
      return FORBIDDEN_MESSAGE;
    }
    if (status === 404 || (status === 400 && /malformed/i.test(describeDetail(detail)))) {
      return NOT_FOUND_MESSAGE;
    }
    return detail === undefined ? "Something went wrong." : describeDetail(detail);
  }
  if (error instanceof Error) {
    return error.message;
  }
  return String(error);
}

/** Render an error line into `container` (announced to screen readers). */
export function showError(container: HTMLElement, error: unknown): void {
  container.append(el("p", { class: "error", role: "alert" }, [errorMessage(error)]));
}

/** Render a transient status line into `container` (polite live region). */
export function showStatus(container: HTMLElement, message: string): void {
  container.append(el("p", { class: "status", "aria-live": "polite" }, [message]));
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
