/**
 * The home feed page (`/`): public projects across all teams, ranked by how
 * many teams have added the paper to their knowledge base. Each project can be
 * added to one of the user's own team knowledge bases.
 */

import { api } from "../../api/client.ts";
import type { FeedItemResponse, MembershipResponse } from "../../api/types.ts";
import { el, link, select } from "../dom.ts";
import type { SessionStore } from "../session.ts";
import { statusBadge } from "../status_label.ts";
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
  const rows = items.map((item) =>
    el("li", {}, [
      link(`/projects/${item.id}`, item.name),
      statusBadge(item.status),
      ...[reproducedLabel(item)].flatMap((label) =>
        label === null ? [] : [el("span", { class: "badge reproduced-count" }, [label])],
      ),
      el("span", { class: "muted" }, [savedLabel(item.kb_add_count)]),
      ...(teams.length === 0 ? [] : [buildAddAction(session, item.id, teams)]),
    ]),
  );
  const note =
    teams.length === 0
      ? [el("p", { class: "hint" }, ["Join a team to save papers to its knowledge base."])]
      : [];
  return el("div", {}, [...note, el("ul", { class: "list" }, rows)]);
}

/** Build the home feed page. */
export function buildFeedPage(session: SessionStore): HTMLElement {
  const region = el("div", {}, []);
  const page = el("section", { class: "page" }, [
    el("h1", {}, ["Home feed"]),
    el("p", { class: "hint" }, [
      "Public reproductions from every team. Open one to see the fixes, the paper's numbers next to the agent's runs, and the forked code.",
    ]),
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
