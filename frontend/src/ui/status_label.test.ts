import { describe, expect, test } from "bun:test";
import { statusBadge, statusClass, statusLabel } from "./status_label.ts";

describe("statusLabel", () => {
  test("keeps the real status and appends flavour text", () => {
    expect(statusLabel("running")).toBe("running · on the slab");
    expect(statusLabel("completed")).toBe("completed · It's alive!");
    expect(statusLabel("failed")).toBe("failed · flatlined");
    expect(statusLabel("rejected")).toBe("rejected · too big to raise");
    expect(statusLabel("submitted")).toBe("submitted · in the morgue queue");
  });

  test("returns unknown statuses unchanged", () => {
    expect(statusLabel("weird")).toBe("weird");
  });
});

describe("statusClass / statusBadge", () => {
  test("maps known and unknown statuses to classes", () => {
    expect(statusClass("failed")).toBe("badge status-failed");
    expect(statusClass("weird")).toBe("badge status-unknown");
  });

  test("builds a badge element", () => {
    const badge = statusBadge("completed");
    expect(badge.className).toBe("badge status-completed");
    expect(badge.textContent).toBe("completed · It's alive!");
  });
});
