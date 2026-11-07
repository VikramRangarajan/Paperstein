import { describe, expect, test } from "bun:test";
import { ApiError } from "../api/client.ts";
import { el } from "./dom.ts";
import { errorMessage, loadInto, runMutation, showError, showStatus } from "./view.ts";

describe("errorMessage", () => {
  test("formats an ApiError with status and detail", () => {
    expect(errorMessage(new ApiError(403, "nope"))).toBe("Error 403: nope");
  });
  test("returns a plain Error's message", () => {
    expect(errorMessage(new Error("boom"))).toBe("boom");
  });
  test("stringifies a non-Error throw", () => {
    expect(errorMessage("weird")).toBe("weird");
  });
});

describe("showError / showStatus", () => {
  test("showError appends an .error line", () => {
    const c = el("div");
    showError(c, new Error("bad"));
    expect(c.querySelector(".error")?.textContent).toBe("bad");
  });
  test("showStatus appends a .status line", () => {
    const c = el("div");
    showStatus(c, "working");
    expect(c.querySelector(".status")?.textContent).toBe("working");
  });
});

describe("loadInto", () => {
  test("renders the loaded value", async () => {
    const region = el("div");
    await loadInto(
      region,
      () => Promise.resolve("hi"),
      (value) => el("p", {}, [value]),
    );
    expect(region.querySelector("p")?.textContent).toBe("hi");
    expect(region.querySelector(".status")).toBeNull();
  });

  test("renders an error line on failure", async () => {
    const region = el("div");
    await loadInto(
      region,
      () => Promise.reject(new ApiError(500, "down")),
      () => el("p", {}, ["unused"]),
    );
    expect(region.querySelector(".error")?.textContent).toBe("Error 500: down");
  });
});

describe("runMutation", () => {
  test("calls onSuccess when the action resolves", async () => {
    const status = el("div");
    let ok = false;
    await runMutation(
      status,
      () => Promise.resolve(),
      () => {
        ok = true;
      },
    );
    expect(ok).toBe(true);
    expect(status.querySelector(".error")).toBeNull();
  });

  test("shows an error and skips onSuccess on failure", async () => {
    const status = el("div");
    let ok = false;
    await runMutation(
      status,
      () => Promise.reject(new Error("no")),
      () => {
        ok = true;
      },
    );
    expect(ok).toBe(false);
    expect(status.querySelector(".error")?.textContent).toBe("no");
  });

  test("works without an onSuccess callback", async () => {
    const status = el("div");
    await runMutation(status, () => Promise.resolve());
    expect(status.querySelector(".error")).toBeNull();
  });
});
