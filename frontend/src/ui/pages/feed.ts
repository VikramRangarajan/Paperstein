/**
 * The home page (`/`): a browser for public projects across all teams, with
 * search, a status filter and sorting. Each project can be added to one of the
 * user's own team knowledge bases.
 */

import { api } from "../../api/client.ts";
import type { FeedItemResponse, MembershipResponse } from "../../api/types.ts";
import { el, link, type Option, select } from "../dom.ts";
import type { SessionStore } from "../session.ts";
import { statusBadge, statusLabel } from "../status_label.ts";
import { loadInto, runMutation } from "../view.ts";

/** The "Add to my team's knowledge base" action for one feed item. */
function buildAddAction(
  session: SessionStore,
  projectId: string,
  teams: MembershipResponse[],
): HTMLElement {
  const status = el("span", { class: "output", role: "status", "aria-live": "polite" });
  const picker = select(
    teams.map((t) => ({ value: t.team_id, label: t.team_name })),
    "Choose a team…",
  );
  picker.setAttribute("aria-label", "Team to add this paper to");
  const add = el(
    "button",
    {
      type: "button",
      class: "small",
      title: "Add to my team's knowledge base",
      "aria-label": "Add to my team's knowledge base",
    },
    ["Add to KB"],
  );
  add.addEventListener("click", () => {
    if (picker.value === "") {
      status.replaceChildren(el("span", { class: "error" }, ["Choose a team first."]));
      return;
    }
    add.disabled = true;
    void runMutation(status, async () => {
      await api.addKnowledgePaper(session.accessToken, picker.value, {
        public_project_id: projectId,
      });
      status.append(el("span", { class: "status" }, ["Added to knowledge base."]));
    }).then(() => {
      add.disabled = false;
      status.setAttribute("role", status.querySelector(".error") === null ? "status" : "alert");
    });
  });
  return el("span", { class: "actions compact" }, [picker, add, status]);
}

/** "1 team saved this" / "N teams saved this". */
function savedLabel(count: number): string {
  return `${count} ${count === 1 ? "team" : "teams"} saved this`;
}

/** "2/3 reproduced" for a project with a report that lists experiments, else nothing. */
export function reproducedLabel(item: FeedItemResponse): string | null {
  const total = item.experiment_count ?? 0;
  if (total === 0) {
    return null;
  }
  return `${item.reproduced_count ?? 0}/${total} reproduced`;
}

export type SortKey = "reproduced" | "newest" | "saved";

const SORTS: { value: SortKey; label: string }[] = [
  { value: "reproduced", label: "Most reproduced first" },
  { value: "newest", label: "Newest" },
  { value: "saved", label: "Most saved" },
];

const STATUS_ORDER = ["completed", "running", "failed", "rejected", "submitted"];

/** Reproduced fraction; -1 for a project without experiments so it sorts last. */
function fraction(item: FeedItemResponse): number {
  const total = item.experiment_count ?? 0;
  return total === 0 ? -1 : (item.reproduced_count ?? 0) / total;
}

/** Return a sorted copy; ties keep the server's order (the sort is stable). */
export function sortItems(items: FeedItemResponse[], key: SortKey): FeedItemResponse[] {
  const sorted = [...items];
  if (key === "newest") {
    return sorted.sort((a, b) => Date.parse(b.created_at) - Date.parse(a.created_at));
  }
  if (key === "saved") {
    return sorted.sort((a, b) => b.kb_add_count - a.kb_add_count);
  }
  return sorted.sort(
    (a, b) => fraction(b) - fraction(a) || (b.reproduced_count ?? 0) - (a.reproduced_count ?? 0),
  );
}

/** Case-insensitive match on project name, paper title and team name. */
export function matchesQuery(item: FeedItemResponse, query: string): boolean {
  const needle = query.trim().toLowerCase();
  return [item.name, item.paper_title ?? "", item.team_name].some((text) =>
    text.toLowerCase().includes(needle),
  );
}

/** One feed row. */
function feedRow(
  session: SessionStore,
  item: FeedItemResponse,
  teams: MembershipResponse[],
): HTMLElement {
  const reproduced = reproducedLabel(item);
  const showTitle = item.paper_title !== null && item.paper_title !== item.name;
  return el("li", { class: "feed-row" }, [
    el("span", { class: "feed-main" }, [
      link(`/projects/${item.id}`, item.name),
      ...(item.paper_title !== null && showTitle
        ? [el("span", { class: "muted feed-paper" }, [item.paper_title])]
        : []),
    ]),
    el("span", { class: "muted feed-team" }, [item.team_name]),
    statusBadge(item.status),
    ...(reproduced === null ? [] : [el("span", { class: "badge reproduced-count" }, [reproduced])]),
    el("span", { class: "muted feed-date" }, [new Date(item.created_at).toLocaleDateString()]),
    el("span", { class: "muted" }, [savedLabel(item.kb_add_count)]),
    ...(teams.length === 0 ? [] : [buildAddAction(session, item.id, teams)]),
  ]);
}

/** A labelled control: a visible label wrapping the input. */
function labelled(text: string, control: HTMLElement): HTMLElement {
  return el("label", { class: "feed-control" }, [el("span", {}, [text]), control]);
}

function renderFeed(
  session: SessionStore,
  items: FeedItemResponse[],
  teams: MembershipResponse[],
): Node {
  if (items.length === 0) {
    return el("p", { class: "empty" }, [
      "No public projects yet. The laboratory is quiet tonight.",
    ]);
  }
  const search = el("input", {
    type: "search",
    placeholder: "Project, paper or team",
    autocomplete: "off",
  });
  const present = new Set(items.map((i) => i.status));
  const statuses = [
    ...STATUS_ORDER.filter((s) => present.has(s as FeedItemResponse["status"])),
    ...[...present].filter((s) => !STATUS_ORDER.includes(s)),
  ];
  const statusOptions: Option[] = [
    { value: "", label: "All" },
    ...statuses.map((s) => ({ value: s, label: statusLabel(s).split(" · ")[0] ?? s })),
  ];
  const statusFilter = select(
    statusOptions.map((o) => ({
      value: o.value,
      label: o.label.replace(/^./, (c) => c.toUpperCase()),
    })),
  );
  const sort = select(SORTS);
  const count = el("p", { class: "muted feed-count", role: "status", "aria-live": "polite" });
  const results = el("div", {}, []);

  const update = (): void => {
    const shown = sortItems(
      items.filter(
        (i) =>
          (statusFilter.value === "" || i.status === statusFilter.value) &&
          matchesQuery(i, search.value),
      ),
      sort.value as SortKey,
    );
    const noun = items.length === 1 ? "public project" : "public projects";
    count.textContent =
      shown.length === items.length
        ? `${items.length} ${noun}`
        : `${shown.length} of ${items.length} match`;
    results.replaceChildren(
      shown.length === 0
        ? el("p", { class: "empty" }, ["No public projects match your search."])
        : el(
            "ul",
            { class: "list" },
            shown.map((item) => feedRow(session, item, teams)),
          ),
    );
  };
  for (const control of [search, statusFilter, sort]) {
    control.addEventListener("input", update);
    control.addEventListener("change", update);
  }
  update();

  const note =
    teams.length === 0
      ? [el("p", { class: "hint" }, ["Join a team to save papers to its knowledge base."])]
      : [];
  return el("div", {}, [
    ...note,
    el("div", { class: "feed-controls" }, [
      labelled("Search", search),
      labelled("Status", statusFilter),
      labelled("Sort by", sort),
    ]),
    count,
    results,
  ]);
}

/** Build the home page: a browser for public projects. */
export function buildFeedPage(session: SessionStore): HTMLElement {
  const region = el("div", {}, []);
  const page = el("section", { class: "page" }, [
    el("h1", {}, ["Public projects"]),
    el("p", { class: "hint" }, ["Reproductions any team has made public."]),
    region,
  ]);
  void loadInto(
    region,
    async () => {
      const [items, teams] = await Promise.all([
        api.getFeed(session.accessToken),
        api.myTeams(session.accessToken),
      ]);
      return { items, teams };
    },
    ({ items, teams }) => renderFeed(session, items, teams),
  );
  return page;
}
