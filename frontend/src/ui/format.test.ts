import { describe, expect, test } from "bun:test";
import { externalHref, formatNumber } from "./format.ts";

describe("format", () => {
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
