/**
 * The team detail page (`/teams/:id`): team name + your role, members list with
 * add/remove, rename, and delete. Leader-only actions are enforced by the
 * backend (403); the controls are shown and errors surfaced inline.
 */

import { api } from "../../api/client.ts";
import type { MemberResponse, TeamDetailResponse } from "../../api/types.ts";
import { el, link } from "../dom.ts";
import { buildForm, field, trimmed } from "../field.ts";
import type { SessionStore } from "../session.ts";
import { loadInto, runMutation, setTitle } from "../view.ts";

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
  const removeStatus = el("div", { class: "output", role: "status", "aria-live": "polite" });

  const rows = members.map((member) => {
    const controls: HTMLElement[] = [];
    if (member.role !== "leader") {
      const remove = el("button", { type: "button", class: "small" }, ["Remove"]);
      remove.addEventListener("click", () => {
        remove.disabled = true;
        void runMutation(
          removeStatus,
          async () => api.removeMember(token, teamId, member.user_id),
          onChanged,
        ).then(() => {
          remove.disabled = false;
          removeStatus.setAttribute(
            "role",
            removeStatus.querySelector(".error") ? "alert" : "status",
          );
        });
      });
      controls.push(remove);
    }
    return el("li", { class: "member-row" }, [
      el("span", { class: "member-name" }, [
        member.name,
        " ",
        el("span", { class: "muted" }, [`@${member.username}`]),
      ]),
      el("span", { class: "badge" }, [member.role]),
      ...controls,
    ]);
  });

  const username = field("Username to add", "their username", "", {
    autocomplete: "off",
    required: true,
  });
  const form = buildForm([username.row], {
    submitLabel: "Add member",
    onSubmit: async () => {
      const added = trimmed(username.input);
      await api.addMember(token, teamId, { username: added });
      username.input.value = "";
      onChanged();
      return `Added ${added}.`;
    },
  });

  return el("section", { class: "card" }, [
    el("h2", {}, ["Members"]),
    el("ul", { class: "list" }, rows),
    removeStatus,
    el("hr", {}, []),
    form,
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
  const name = field("Team name", "", team.name, { required: true });
  const rename = buildForm([name.row], {
    submitLabel: "Rename team",
    onSubmit: async () => {
      await api.updateTeam(token, team.id, { name: trimmed(name.input) });
      return undefined;
    },
    onDone: onChanged,
  });
  const remove = buildForm([], {
    submitLabel: "Delete team",
    confirmLabel: "Really delete?",
    danger: true,
    onSubmit: async () => {
      await api.deleteTeam(token, team.id);
      return undefined;
    },
    onDone: goToAccount,
  });

  return el("section", { class: "card" }, [
    el("h2", {}, ["Manage (leader only)"]),
    rename,
    el("hr", {}, []),
    el("p", { class: "hint" }, ["Deleting a team removes its projects and data."]),
    remove,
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
  const heading = el("h1", {}, ["Team"]);
  const page = el("section", { class: "page" }, [heading, region]);

  const load = async (): Promise<TeamData> => {
    const [team, members] = await Promise.all([
      api.getTeam(token, teamId),
      api.listMembers(token, teamId),
    ]);
    return { team, members };
  };

  const render = (): void => {
    void loadInto(region, load, (data) => {
      heading.textContent = data.team.name;
      setTitle(data.team.name);
      return el("div", {}, [
        el("p", { class: "muted" }, [
          `You are ${data.team.role === "leader" ? "a leader" : "a member"} of this team.`,
        ]),
        el("p", {}, [link(`/teams/${teamId}/knowledge`, "Knowledge base")]),
        buildMembers(session, teamId, data.members, render),
        buildManage(session, data.team, render, () => navigate("/account")),
      ]);
    });
  };
  render();
  return page;
}
