import { describe, expect, test } from "bun:test";
import { mountApp } from "./ui/app.ts";

describe("mountApp (bootstrap)", () => {
  test("mounts the signed-out auth page into a fresh root", async () => {
    globalThis.location.href = "http://localhost/";
    const root = document.createElement("div");
    await mountApp(root);
    expect(root.querySelector(".auth-page")).not.toBeNull();
  });

  test("is a no-op when the root element is null", async () => {
    await expect(mountApp(null)).resolves.toBeUndefined();
  });
});
