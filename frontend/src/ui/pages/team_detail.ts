/**
 * The team detail page (`/teams/:id`): team name + your role, members list with
 * add/remove, rename, and delete. Leader-only actions are enforced by the
 * backend (403); the controls are shown and errors surfaced inline.
 */

import { api } from "../../api/client.ts";
import type { MemberResponse, TeamDetailResponse } from "../../api/types.ts";
import { clear, el, link } from "../dom.ts";
import { field } from "../field.ts";
import type { SessionStore } from "../session.ts";
import { loadInto, runMutation } from "../view.ts";

interface TeamData {
  team: TeamDetailResponse;
  members: MemberResponse[];
}

/** Members card: list members and (leader) add by username / remove. */
function buildMembers(
  session: SessionStore,
  teamId: string,
  members: MemberResponse[],
  onChanged: () => void,
): HTMLElement {
  const token = session.accessToken;
  const status = el("div", { class: "output" });

  const rows = members.map((member) => {
    const remove = el("button", { type: "button", class: "small" }, ["Remove"]);
    remove.addEventListener("click", () => {
      void runMutation(
        status,
        async () => api.removeMember(token, teamId, member.user_id),
        onChanged,
      );
    });
    const controls: HTMLElement[] = member.role === "leader" ? [] : [remove];
    return el("li", {}, [
      el("span", {}, [`${member.name} (${member.username})`]),
      el("span", { class: "badge" }, [member.role]),
      ...controls,
    ]);
  });

  const username = field("Username to add", "bob");
  const add = el("button", { type: "button" }, ["Add member"]);
  add.addEventListener("click", () => {
    void runMutation(
      status,
      async () => {
        await api.addMember(token, teamId, { username: username.input.value });
      },
      () => {
        username.input.value = "";
        onChanged();
      },
    );
  });

  return el("section", { class: "card" }, [
    el("h2", {}, ["Members"]),
    el("ul", { class: "list" }, rows),
    el("hr", {}, []),
    username.row,
    add,
    status,
  ]);
}

/** Manage card: rename and delete the team (leader-only on the backend). */
function buildManage(
  session: SessionStore,
  team: TeamDetailResponse,
  onChanged: () => void,
  goToAccount: () => void,
): HTMLElement {
  const token = session.accessToken;
  const status = el("div", { class: "output" });

  const name = field("Team name", "", team.name);
  const save = el("button", { type: "button" }, ["Rename team"]);
  save.addEventListener("click", () => {
    void runMutation(
      status,
      async () => {
        await api.updateTeam(token, team.id, { name: name.input.value });
      },
      onChanged,
    );
  });

  const confirm = el("input", { type: "checkbox" });
  const deleteButton = el("button", { type: "button", class: "danger" }, ["Delete team"]);
  deleteButton.addEventListener("click", () => {
    if (!confirm.checked) {
      clear(status);
      status.append(el("p", { class: "error" }, ["Tick the confirm box to delete."]));
      return;
    }
    void runMutation(status, async () => api.deleteTeam(token, team.id), goToAccount);
  });

  return el("section", { class: "card" }, [
    el("h2", {}, ["Manage (leader only)"]),
    name.row,
    save,
    el("hr", {}, []),
    el("p", { class: "hint" }, ["Deleting a team removes its projects and data."]),
    el("label", { class: "inline" }, [confirm, el("span", {}, [" Confirm delete"])]),
    deleteButton,
    status,
  ]);
}

/** Build the team detail page for the given team id. */
export function buildTeamDetailPage(
  session: SessionStore,
  teamId: string,
  navigate: (path: string) => void,
): HTMLElement {
  const token = session.accessToken;
  const region = el("div", {}, []);
  const page = el("section", { class: "page" }, [el("h1", {}, ["Team"]), region]);

  const load = async (): Promise<TeamData> => {
    const [team, members] = await Promise.all([
      api.getTeam(token, teamId),
      api.listMembers(token, teamId),
    ]);
    return { team, members };
  };

  const render = (): void => {
    void loadInto(region, load, (data) =>
      el("div", {}, [
        el("h2", {}, [`${data.team.name} — you are ${data.team.role}`]),
        el("p", {}, [link(`/teams/${teamId}/knowledge`, "Knowledge base")]),
        buildMembers(session, teamId, data.members, render),
        buildManage(session, data.team, render, () => navigate("/account")),
      ]),
    );
  };
  render();
  return page;
}
