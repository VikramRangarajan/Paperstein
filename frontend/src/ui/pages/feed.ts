/**
 * The home feed page (`/`): public projects across all teams, ranked by how
 * many teams have added the paper to their knowledge base.
 */

import { api } from "../../api/client.ts";
import type { FeedItemResponse } from "../../api/types.ts";
import { el, link } from "../dom.ts";
import type { SessionStore } from "../session.ts";
import { loadInto } from "../view.ts";

function renderFeed(items: FeedItemResponse[]): Node {
  if (items.length === 0) {
    return el("p", { class: "empty" }, ["No public projects yet."]);
  }
  const rows = items.map((item) =>
    el("li", {}, [
      link(`/projects/${item.id}`, item.id),
      el("span", { class: "badge" }, [item.status]),
      el("span", { class: "muted" }, [`${item.kb_add_count} team(s) saved this`]),
    ]),
  );
  return el("ul", { class: "list" }, rows);
}

/** Build the home feed page. */
export function buildFeedPage(session: SessionStore): HTMLElement {
  const region = el("div", {}, []);
  const page = el("section", { class: "page" }, [el("h1", {}, ["Home feed"]), region]);
  void loadInto(region, () => api.getFeed(session.accessToken), renderFeed);
  return page;
}
