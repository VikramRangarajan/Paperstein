import { describe, expect, test } from "bun:test";
import { mountApp } from "./ui/app.ts";

describe("mountApp (bootstrap)", () => {
  test("mounts the login screen into a signed-out root", async () => {
    const root = document.createElement("div");
    await mountApp(root);
    expect(root.querySelector("main.login")).not.toBeNull();
  });

  test("is a no-op when the root element is null", async () => {
    await expect(mountApp(null)).resolves.toBeUndefined();
  });
});
