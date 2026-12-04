import { describe, expect, test } from "bun:test";
import { buildDowntimeBanner, CLUSTER_DOWNTIME_MESSAGE } from "./banner.ts";

describe("buildDowntimeBanner", () => {
  test("is a labelled, non-interactive aside carrying the message", () => {
    const banner = buildDowntimeBanner();
    expect(banner.tagName).toBe("ASIDE");
    expect(banner.getAttribute("aria-label")).toBe("Cluster downtime warning");
    expect(banner.getAttribute("role")).toBe("status");
    expect(banner.textContent).toContain(CLUSTER_DOWNTIME_MESSAGE);
    expect(banner.querySelector("button, a, [tabindex]")).toBeNull();
  });
});
