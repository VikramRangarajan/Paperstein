/**
 * The signed-in app shell: a sidebar with nav links and a log-out button, and a
 * content slot the router fills with the active page.
 *
 * Nav links are in-app (`data-link`) so the router handles them without a
 * reload; the active path is marked so the sidebar highlights where you are.
 */

import type { CurrentUserResponse } from "../api/types.ts";
import { el, link } from "./dom.ts";

interface NavItem {
  href: string;
  label: string;
}

const NAV: NavItem[] = [
  { href: "/", label: "Home" },
  { href: "/projects", label: "Projects" },
  { href: "/account", label: "Account" },
];

/** Build the sidebar, marking the entry whose href matches `activePath`. */
function buildSidebar(
  user: CurrentUserResponse,
  activePath: string,
  onSignOut: () => void,
): HTMLElement {
  const items = NAV.map((item) => {
    const isActive = item.href === "/" ? activePath === "/" : activePath.startsWith(item.href);
    const anchor = link(item.href, item.label, isActive ? { class: "active" } : {});
    return el("li", {}, [anchor]);
  });

  const signOut = el("button", { type: "button", class: "small" }, ["Log out"]);
  signOut.addEventListener("click", onSignOut);

  return el("nav", { class: "sidebar" }, [
    el("div", { class: "brand" }, ["Paperstein 🧟"]),
    el("ul", {}, items),
    el("div", { class: "who" }, [`${user.name}`, signOut]),
  ]);
}

/**
 * Build the shell around `content`, highlighting `activePath` in the sidebar.
 */
export function buildShell(
  user: CurrentUserResponse,
  activePath: string,
  content: HTMLElement,
  onSignOut: () => void,
): HTMLElement {
  return el("div", { class: "layout" }, [
    buildSidebar(user, activePath, onSignOut),
    el("main", { class: "content" }, [content]),
  ]);
}
