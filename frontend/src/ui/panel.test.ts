import { describe, expect, test } from "bun:test";
import { ApiError } from "../api/client.ts";
import { el } from "./dom.ts";
import { buildPanel, errorMessage, runAction } from "./panel.ts";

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

describe("runAction", () => {
  test("renders the JSON result on success", async () => {
    const output = el("div");
    await runAction(output, () => Promise.resolve({ ok: true }));
    const pre = output.querySelector("pre.json");
    expect(pre?.textContent).toContain('"ok": true');
  });

  test("renders a placeholder when the result is nullish", async () => {
    const output = el("div");
    await runAction(output, () => Promise.resolve(undefined));
    expect(output.querySelector("pre.json")?.textContent).toBe('"(no content)"');
  });

  test("renders an error line on failure", async () => {
    const output = el("div");
    await runAction(output, () => Promise.reject(new ApiError(404, "gone")));
    const error = output.querySelector(".error");
    expect(error?.textContent).toBe("Error 404: gone");
    expect(output.querySelector("pre.json")).toBeNull();
  });
});

describe("buildPanel", () => {
  test("renders the title, fields, and button", () => {
    const row = el("label", {}, ["f"]);
    const panel = buildPanel("My panel", [row], "Go", () => Promise.resolve("done"));
    expect(panel.root.querySelector("h2")?.textContent).toBe("My panel");
    expect(panel.root.querySelector("button")?.textContent).toBe("Go");
    expect(panel.root.contains(row)).toBe(true);
  });

  test("clicking the button runs the action and shows the result", async () => {
    let ran = false;
    const panel = buildPanel("P", [], "Run", () => {
      ran = true;
      return Promise.resolve("value");
    });
    panel.root.querySelector("button")?.dispatchEvent(new Event("click"));
    // Let the microtask from the click handler settle.
    await panel.run();
    expect(ran).toBe(true);
    expect(panel.output.querySelector("pre.json")?.textContent).toContain("value");
  });

  test("run() can be awaited directly", async () => {
    const panel = buildPanel("P", [], "Run", () => Promise.resolve(42));
    await panel.run();
    expect(panel.output.querySelector("pre.json")?.textContent).toBe("42");
  });
});
