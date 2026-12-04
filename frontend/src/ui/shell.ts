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
  { href: "/knowledge", label: "Knowledge base" },
  { href: "/account", label: "Account" },
];

/** A team's knowledge base page, e.g. `/teams/t1/knowledge`. */
const TEAM_KNOWLEDGE = /^\/teams\/[^/]+\/knowledge\/?$/;

/** Whether a nav entry is the current section (other team pages belong to Account). */
function isNavActive(href: string, activePath: string): boolean {
  if (href === "/") {
    return activePath === "/";
  }
  if (href === "/knowledge" && TEAM_KNOWLEDGE.test(activePath)) {
    return true;
  }
  if (href === "/account" && activePath.startsWith("/teams/")) {
    return !TEAM_KNOWLEDGE.test(activePath);
  }
  return activePath === href || activePath.startsWith(`${href}/`);
}

/** Build the sidebar, marking the entry whose href matches `activePath`. */
function buildSidebar(
  user: CurrentUserResponse,
  activePath: string,
  onSignOut: () => void,
): HTMLElement {
  const items = NAV.map((item) => {
    const isActive = isNavActive(item.href, activePath);
    const anchor = link(
      item.href,
      item.label,
      isActive ? { class: "active", "aria-current": "page" } : {},
    );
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
