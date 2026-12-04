import { describe, expect, test } from "bun:test";
import { capitalise, externalHref, formatNumber, humanise, splitPaperRef } from "./format.ts";

describe("format", () => {
  test("capitalise and humanise tidy up labels", () => {
    expect(capitalise("public")).toBe("Public");
    expect(humanise("repo_expected")).toBe("Repo expected");
  });

  test("splitPaperRef separates the reference from the surrounding text", () => {
    expect(splitPaperRef("1706.03762")).toEqual({ ref: "1706.03762", rest: "" });
    expect(splitPaperRef("Table 1 in https://arxiv.org/abs/1706.03762.")).toEqual({
      ref: "https://arxiv.org/abs/1706.03762",
      rest: "Table 1 in",
    });
    expect(splitPaperRef("Attention (arXiv:1706.03762)")).toEqual({
      ref: "arXiv:1706.03762",
      rest: "Attention",
    });
    expect(splitPaperRef("  just words ")).toEqual({ ref: null, rest: "just words" });
    expect(splitPaperRef("")).toEqual({ ref: null, rest: "" });
  });

  test("formatNumber keeps at most 4 decimals and drops trailing zeros", () => {
    expect(formatNumber(0.123456)).toBe("0.1235");
    expect(formatNumber(0.5)).toBe("0.5");
    expect(formatNumber(3)).toBe("3");
  });

  test("externalHref links arXiv ids and http(s) URLs only", () => {
    expect(externalHref("arXiv:1607.01759")).toBe("https://arxiv.org/abs/1607.01759");
    expect(externalHref("https://example.com/a")).toBe("https://example.com/a");
    expect(externalHref("1607.01759v2")).toBe("https://arxiv.org/abs/1607.01759v2");
    expect(externalHref("javascript:alert(1)")).toBeNull();
    expect(externalHref("some title")).toBeNull();
  });
});
