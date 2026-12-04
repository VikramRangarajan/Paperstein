import { afterEach, beforeEach, describe, expect, mock, test } from "bun:test";
import {
  buildSubmissionsNotice,
  FALLBACK_DISABLED_MESSAGE,
  loadAppConfig,
  setSubmissionsDisabledReason,
  submissionsDisabledReason,
} from "./config.ts";
import { stubRoutes } from "./test_support.ts";

beforeEach(() => setSubmissionsDisabledReason(null));
afterEach(() => {
  mock.restore();
  setSubmissionsDisabledReason(null);
});

describe("app config", () => {
  test("enabled: no reason, no notice, and no change to report", async () => {
    stubRoutes({
      "GET /api/config": () => ({
        status: 200,
        body: { submissions_enabled: true, submissions_disabled_reason: null },
      }),
    });
    expect(await loadAppConfig()).toBe(false);
    expect(submissionsDisabledReason()).toBeNull();
    expect(buildSubmissionsNotice()).toBeNull();
  });

  test("disabled: stores the server's reason and reports a change once", async () => {
    stubRoutes({
      "GET /api/config": () => ({
        status: 200,
        body: { submissions_enabled: false, submissions_disabled_reason: "Closed." },
      }),
    });
    expect(await loadAppConfig()).toBe(true);
    expect(submissionsDisabledReason()).toBe("Closed.");
    expect(await loadAppConfig()).toBe(false);
  });

  test("disabled without a reason uses the fallback text", async () => {
    stubRoutes({
      "GET /api/config": () => ({
        status: 200,
        body: { submissions_enabled: false, submissions_disabled_reason: null },
      }),
    });
    await loadAppConfig();
    expect(submissionsDisabledReason()).toBe(FALLBACK_DISABLED_MESSAGE);
  });

  test("a failed request assumes submissions are enabled", async () => {
    setSubmissionsDisabledReason("stale");
    stubRoutes({ "GET /api/config": () => ({ status: 500, body: { detail: "boom" } }) });
    expect(await loadAppConfig()).toBe(true);
    expect(submissionsDisabledReason()).toBeNull();
  });

  test("the notice is a non-interactive status aside carrying the reason", () => {
    setSubmissionsDisabledReason("Closed.");
    const notice = buildSubmissionsNotice();
    expect(notice?.tagName).toBe("ASIDE");
    expect(notice?.getAttribute("role")).toBe("status");
    expect(notice?.textContent).toContain("Closed.");
    expect(notice?.querySelector("button, a, [tabindex]")).toBeNull();
  });
});
