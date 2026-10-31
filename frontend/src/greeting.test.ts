import { describe, expect, test } from "bun:test";
import { greeting } from "./greeting.ts";

describe("greeting", () => {
  test("returns a personalized banner for a non-empty name", () => {
    expect(greeting("Ada")).toBe("Hello, Ada, from Paperstein!");
  });

  test("trims surrounding whitespace from the name", () => {
    expect(greeting("  Grace  ")).toBe("Hello, Grace, from Paperstein!");
  });

  test("falls back to a generic banner for an empty name", () => {
    expect(greeting("")).toBe("Hello from Paperstein!");
  });

  test("falls back to a generic banner for a whitespace-only name", () => {
    expect(greeting("   ")).toBe("Hello from Paperstein!");
  });
});
