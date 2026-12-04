import { describe, expect, test } from "bun:test";
import { ApiError } from "../api/client.ts";
import { el } from "./dom.ts";
import {
  errorMessage,
  loadInto,
  runMutation,
  setTitle,
  showError,
  showStatus,
  UNREACHABLE_MESSAGE,
} from "./view.ts";

describe("errorMessage", () => {
  test("maps network failures and 5xx to the unreachable message", () => {
    expect(errorMessage(new ApiError(0, "x"))).toBe(UNREACHABLE_MESSAGE);
    expect(errorMessage(new ApiError(502, "<html>"))).toBe(UNREACHABLE_MESSAGE);
    expect(errorMessage(new ApiError(503, undefined))).toBe(UNREACHABLE_MESSAGE);
    expect(errorMessage(new ApiError(503, { not: "text" }))).toBe(UNREACHABLE_MESSAGE);
  });

  test("shows the server's text for a 503 that carries one", () => {
    expect(errorMessage(new ApiError(503, "Submissions are closed."))).toBe(
      "Submissions are closed.",
    );
  });
  test("maps 403 to the access message", () => {
    expect(errorMessage(new ApiError(403, "nope"))).toBe("You don't have access to this.");
  });
  test("maps 404 and a malformed-id 400 to the not-found message", () => {
    expect(errorMessage(new ApiError(404, "gone"))).toBe("That page doesn't exist.");
    expect(errorMessage(new ApiError(400, "Malformed project identifier"))).toBe(
      "That page doesn't exist.",
    );
  });
  test("joins pydantic messages for a 422 without a status prefix", () => {
    const detail = [{ msg: "too short" }, { msg: "bad value" }];
    expect(errorMessage(new ApiError(422, detail))).toBe("too short; bad value");
  });
  test("uses the server detail for other errors", () => {
    expect(errorMessage(new ApiError(400, "Name taken"))).toBe("Name taken");
    expect(errorMessage(new ApiError(401, "Invalid credentials"))).toBe("Invalid credentials");
  });
  test("falls back to a generic line when there is no detail", () => {
    expect(errorMessage(new ApiError(409, undefined))).toBe("Something went wrong.");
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
    expect(c.querySelector(".error")?.getAttribute("role")).toBe("alert");
  });
  test("showStatus appends a .status line", () => {
    const c = el("div");
    showStatus(c, "working");
    expect(c.querySelector(".status")?.textContent).toBe("working");
    expect(c.querySelector(".status")?.getAttribute("aria-live")).toBe("polite");
  });
});

describe("setTitle", () => {
  test("appends the app name, or resets to it", () => {
    setTitle("Projects");
    expect(document.title).toBe("Projects · Paperstein");
    setTitle();
    expect(document.title).toBe("Paperstein");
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
    expect(region.querySelector(".error")?.textContent).toBe(UNREACHABLE_MESSAGE);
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
