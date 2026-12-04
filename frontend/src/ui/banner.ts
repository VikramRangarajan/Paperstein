/**
 * The cluster downtime warning banner, shown at the top of every page.
 *
 * To remove it later, delete this module and its one call in `app.ts`.
 */

import { el } from "./dom.ts";

/** The banner message. Edit or delete here when the downtime is over. */
export const CLUSTER_DOWNTIME_MESSAGE =
  "The cluster that will be running these experiments will be down from December 4th to December 6th and maybe longer, so experiment running will not work during these dates, check back in later.";

/** Build the (non-dismissible, non-focusable) warning banner. */
export function buildDowntimeBanner(): HTMLElement {
  return el(
    "aside",
    { class: "banner-warning", "aria-label": "Cluster downtime warning", role: "status" },
    [el("span", { "aria-hidden": "true" }, ["⚠ "]), CLUSTER_DOWNTIME_MESSAGE],
  );
}
