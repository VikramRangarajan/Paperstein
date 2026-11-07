import { describe, expect, test } from "bun:test";
import { field, optionalText } from "./field.ts";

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
