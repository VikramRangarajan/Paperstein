import { greeting } from "./greeting.ts";

/**
 * Wire the greeting banner into the given root element.
 *
 * No-op when the root is missing, so callers can pass the result of a
 * `querySelector` directly without a separate null check.
 */
export function mount(root: HTMLElement | null): void {
  if (!root) {
    return;
  }
  const banner = document.createElement("h1");
  banner.textContent = greeting("");
  root.appendChild(banner);
}

mount(document.querySelector<HTMLDivElement>("#app"));
