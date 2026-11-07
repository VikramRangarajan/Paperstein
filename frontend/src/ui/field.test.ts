import { describe, expect, test } from "bun:test";
import { field, optionalInt, optionalText } from "./field.ts";

describe("field", () => {
  test("builds a labelled input row", () => {
    const { row, input } = field("Team id", "placeholder", "preset");
    expect(row.tagName).toBe("LABEL");
    expect(row.querySelector("span")?.textContent).toBe("Team id");
    expect(input.getAttribute("placeholder")).toBe("placeholder");
    expect(input.value).toBe("preset");
  });

  test("defaults placeholder and value to empty", () => {
    const { input } = field("Label");
    expect(input.getAttribute("placeholder")).toBe("");
    expect(input.value).toBe("");
  });
});

describe("optionalInt", () => {
  test("parses an integer value", () => {
    const { input } = field("Limit", "", "25");
    expect(optionalInt(input)).toBe(25);
  });

  test("returns undefined for a blank value", () => {
    const { input } = field("Limit", "", "   ");
    expect(optionalInt(input)).toBeUndefined();
  });

  test("returns undefined for a non-numeric value", () => {
    const { input } = field("Limit", "", "abc");
    expect(optionalInt(input)).toBeUndefined();
  });
});

describe("optionalText", () => {
  test("returns the trimmed value", () => {
    const { input } = field("Ref", "", "  hello  ");
    expect(optionalText(input)).toBe("hello");
  });

  test("returns undefined for a blank value", () => {
    const { input } = field("Ref", "", "  ");
    expect(optionalText(input)).toBeUndefined();
  });
});
