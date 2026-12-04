/**
 * The knowledge base entry page (`/knowledge`): sends you to your team's
 * knowledge base, or lets you choose when you belong to several teams.
 */

import { api } from "../../api/client.ts";
import type { MembershipResponse } from "../../api/types.ts";
import { el, link } from "../dom.ts";
import type { SessionStore } from "../session.ts";
import { loadInto, setTitle } from "../view.ts";

/** Render the team chooser, or the empty state when there are no teams. */
function renderTeams(teams: MembershipResponse[]): Node {
  if (teams.length === 0) {
    return el("p", { class: "empty" }, [
      "Join or create a team to start a knowledge base. ",
      link("/account", "Go to Account"),
    ]);
  }
  return el("div", {}, [
    el("h2", {}, ["Choose a team's knowledge base"]),
    el(
      "ul",
      { class: "list" },
      teams.map((t) =>
        el("li", {}, [
          link(`/teams/${t.team_id}/knowledge`, t.team_name),
          el("span", { class: "badge" }, [t.role]),
        ]),
      ),
    ),
  ]);
}

/** Build the `/knowledge` page; `replace` swaps the URL without a history entry. */
export function buildKnowledgeIndexPage(
  session: SessionStore,
  replace: (path: string) => void,
): HTMLElement {
  setTitle("Knowledge base");
  const region = el("div", {}, []);
  void loadInto(
    region,
    async () => {
      const teams = await api.myTeams(session.accessToken);
      if (teams.length === 1) {
        replace(`/teams/${teams[0].team_id}/knowledge`);
      }
      return teams;
    },
    (teams) =>
      teams.length === 1 ? el("p", { class: "status" }, ["Opening…"]) : renderTeams(teams),
  );
  return el("section", { class: "page" }, [el("h1", {}, ["Knowledge base"]), region]);
}
