import { describe, expect, test } from "bun:test";
import { clear, el, link, select } from "./dom.ts";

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

describe("select", () => {
  test("builds options from values and labels", () => {
    const node = select([
      { value: "a", label: "Alpha" },
      { value: "b", label: "Beta" },
    ]);
    const options = [...node.querySelectorAll("option")];
    expect(options.map((o) => o.value)).toEqual(["a", "b"]);
    expect(options.map((o) => o.textContent)).toEqual(["Alpha", "Beta"]);
  });

  test("prepends a disabled, selected placeholder when given", () => {
    const node = select([{ value: "a", label: "Alpha" }], "Pick one…");
    const first = node.querySelector("option") as HTMLOptionElement;
    expect(first.value).toBe("");
    expect(first.textContent).toBe("Pick one…");
    expect(first.disabled).toBe(true);
    expect(first.selected).toBe(true);
    expect(node.querySelectorAll("option").length).toBe(2);
  });

  test("omits the placeholder when not given", () => {
    const node = select([{ value: "a", label: "Alpha" }]);
    expect(node.querySelectorAll("option").length).toBe(1);
  });
});

describe("link", () => {
  test("builds a data-link anchor with the href and text label", () => {
    const anchor = link("/projects", "Projects");
    expect(anchor.tagName).toBe("A");
    expect(anchor.getAttribute("href")).toBe("/projects");
    expect(anchor.hasAttribute("data-link")).toBe(true);
    expect(anchor.textContent).toBe("Projects");
  });

  test("merges extra attributes", () => {
    const anchor = link("/", "Home", { class: "active" });
    expect(anchor.getAttribute("class")).toBe("active");
  });

  test("sets the label as text, not HTML", () => {
    const anchor = link("/", "<b>x</b>");
    expect(anchor.querySelector("b")).toBeNull();
    expect(anchor.textContent).toBe("<b>x</b>");
  });
});
