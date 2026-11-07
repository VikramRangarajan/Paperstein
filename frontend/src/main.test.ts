import { describe, expect, test } from "bun:test";
import { mountApp } from "./ui/app.ts";

describe("mountApp (bootstrap)", () => {
  test("mounts the login screen into a signed-out root", () => {
    const root = document.createElement("div");
    mountApp(root);
    expect(root.querySelector("section.login")).not.toBeNull();
  });

  test("is a no-op when the root element is null", () => {
    expect(() => mountApp(null)).not.toThrow();
  });
});
