/**
 * Public runtime configuration (`GET /api/config`), fetched once at app start.
 *
 * It tells the UI whether this deployment accepts new reproductions. The hosted
 * demo cannot run the Kiro agent, so it says so up front instead of letting a
 * submission fail. If the request fails, submissions are assumed enabled.
 */

import { api } from "../api/client.ts";
import { el } from "./dom.ts";

let disabledReason: string | null = null;

/** Shown if the server reports submissions off without giving a reason. */
export const FALLBACK_DISABLED_MESSAGE = "New reproductions are turned off on this site.";

/** The reason submissions are off, or `null` when they are on. */
export function submissionsDisabledReason(): string | null {
  return disabledReason;
}

/** Set the reason directly (tests, and the fetch below). */
export function setSubmissionsDisabledReason(reason: string | null): void {
  disabledReason = reason;
}

/**
 * Fetch the config once; any failure leaves submissions enabled.
 *
 * Resolves to `true` when the result differs from before (the caller should re-render).
 */
export async function loadAppConfig(): Promise<boolean> {
  const before = disabledReason;
  try {
    const config = await api.config();
    disabledReason = config.submissions_enabled
      ? null
      : (config.submissions_disabled_reason ?? FALLBACK_DISABLED_MESSAGE);
  } catch {
    disabledReason = null;
  }
  return disabledReason !== before;
}

/** The non-dismissible notice for the top of every page, or `null` when submissions are on. */
export function buildSubmissionsNotice(): HTMLElement | null {
  if (disabledReason === null) {
    return null;
  }
  return el(
    "aside",
    { class: "banner-warning", "aria-label": "Hosted demo notice", role: "status" },
    [el("span", { "aria-hidden": "true" }, ["⚠ "]), disabledReason],
  );
}
