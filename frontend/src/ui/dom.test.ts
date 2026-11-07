import { describe, expect, test } from "bun:test";
import { clear, el, jsonBlock } from "./dom.ts";

describe("el", () => {
  test("creates an element with attributes and string children", () => {
    const node = el("button", { type: "button", class: "x" }, ["Click"]);
    expect(node.tagName).toBe("BUTTON");
    expect(node.getAttribute("type")).toBe("button");
    expect(node.getAttribute("class")).toBe("x");
    expect(node.textContent).toBe("Click");
  });

  test("appends node children as-is", () => {
    const child = el("span", {}, ["inner"]);
    const node = el("div", {}, [child]);
    expect(node.firstElementChild).toBe(child);
  });

  test("defaults attributes and children to empty", () => {
    const node = el("p");
    expect(node.tagName).toBe("P");
    expect(node.childNodes.length).toBe(0);
  });
});

describe("clear", () => {
  test("removes every child", () => {
    const node = el("div", {}, ["a", el("span", {}, ["b"])]);
    expect(node.childNodes.length).toBe(2);
    clear(node);
    expect(node.childNodes.length).toBe(0);
  });
});

describe("jsonBlock", () => {
  test("renders a value as pretty JSON in a pre.json", () => {
    const pre = jsonBlock({ a: 1 });
    expect(pre.tagName).toBe("PRE");
    expect(pre.getAttribute("class")).toBe("json");
    expect(pre.textContent).toBe('{\n  "a": 1\n}');
  });
});
