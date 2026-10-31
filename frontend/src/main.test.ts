import { describe, expect, test } from "bun:test";
import { greeting } from "./greeting.ts";
import { mount } from "./main.ts";

describe("mount", () => {
  test("appends the greeting banner when the root element exists", () => {
    const root = document.createElement("div");

    mount(root);

    const banner = root.querySelector("h1");
    expect(banner).not.toBeNull();
    expect(banner?.textContent).toBe(greeting(""));
  });

  test("is a no-op when the root element is null", () => {
    expect(() => mount(null)).not.toThrow();
  });
});
