/**
 * The account page (`/account`): profile (view + edit display name), change
 * password, delete account, and team management (list my teams, create a team,
 * each team linking to its detail page). Grouped here because it is all about
 * the user's identity and permissions.
 */

import { api } from "../../api/client.ts";
import type { CurrentUserResponse, MembershipResponse } from "../../api/types.ts";
import { el, link } from "../dom.ts";
import { buildForm, field, trimmed } from "../field.ts";
import type { SessionStore } from "../session.ts";
import { loadInto } from "../view.ts";

/** Profile card: show identity, edit display name. */
function buildProfileCard(session: SessionStore, user: CurrentUserResponse): HTMLElement {
  const name = field("Display name", "", user.name, { required: true });
  const form = buildForm([name.row], {
    submitLabel: "Save name",
    onSubmit: async () => {
      const updated = await api.updateProfile(session.accessToken, { name: trimmed(name.input) });
      // Update quietly: signIn would re-render the page and wipe this message.
      session.updateUser(updated);
      const who = document.querySelector(".sidebar .who");
      if (who?.firstChild) {
        who.firstChild.textContent = updated.name;
      }
      return "Saved";
    },
  });
  return el("section", { class: "card" }, [
    el("h2", {}, ["Profile"]),
    el("p", { class: "muted" }, [`Username: ${user.username} (cannot be changed)`]),
    form,
  ]);
}

/** Change-password card. */
function buildPasswordCard(session: SessionStore): HTMLElement {
  const current = field("Current password", "", "", {
    type: "password",
    autocomplete: "current-password",
    required: true,
  });
  const next = field("New password (at least 8 characters)", "", "", {
    type: "password",
    autocomplete: "new-password",
    required: true,
  });
  next.input.minLength = 8;
  const form = buildForm([current.row, next.row], {
    submitLabel: "Change password",
    onSubmit: async () => {
      await api.changePassword(session.accessToken, {
        current_password: current.input.value,
        new_password: next.input.value,
      });
      current.input.value = "";
      next.input.value = "";
      return "Password changed.";
    },
  });
  return el("section", { class: "card" }, [el("h2", {}, ["Change password"]), form]);
}

/** Delete-account card (blocked by the backend while leading a team → 409). */
function buildDeleteCard(session: SessionStore, onDeleted: () => void): HTMLElement {
  const form = buildForm([], {
    submitLabel: "Delete my account",
    confirmLabel: "Really delete?",
    danger: true,
    onSubmit: async () => {
      await api.deleteAccount(session.accessToken);
      session.signOut();
      return undefined;
    },
    onDone: onDeleted,
  });
  return el("section", { class: "card" }, [
    el("h2", {}, ["Delete account"]),
    el("p", { class: "hint" }, ["You must leave or delete any teams you lead first."]),
    form,
  ]);
}

/** Teams card: list my teams (link to detail) and create a new team. */
function buildTeamsCard(session: SessionStore): HTMLElement {
  const token = session.accessToken;
  const listRegion = el("div", {}, []);

  const renderTeams = (teams: MembershipResponse[]): Node => {
    if (teams.length === 0) {
      return el("p", { class: "empty" }, ["You are in no teams yet."]);
    }
    return el(
      "ul",
      { class: "list" },
      teams.map((t) =>
        el("li", {}, [
          link(`/teams/${t.team_id}`, t.team_name),
          el("span", { class: "badge" }, [t.role]),
        ]),
      ),
    );
  };
  const refresh = (): void => {
    void loadInto(listRegion, () => api.myTeams(token), renderTeams);
  };

  const name = field("New team name", "e.g. Vision lab", "", { required: true });
  const form = buildForm([name.row], {
    submitLabel: "Create team",
    onSubmit: async () => {
      const teamName = trimmed(name.input);
      await api.createTeam(token, { name: teamName });
      name.input.value = "";
      refresh();
      return `Created team "${teamName}".`;
    },
  });

  refresh();
  return el("section", { class: "card" }, [
    el("h2", {}, ["Teams"]),
    listRegion,
    el("hr", {}, []),
    form,
  ]);
}

/** Build the account page. */
export function buildAccountPage(
  session: SessionStore,
  navigate: (path: string) => void,
): HTMLElement {
  const region = el("div", {}, []);
  const page = el("section", { class: "page" }, [el("h1", {}, ["Account"]), region]);
  void loadInto(
    region,
    () => api.me(session.accessToken),
    (user) =>
      el("div", {}, [
        buildProfileCard(session, user),
        buildPasswordCard(session),
        buildTeamsCard(session),
        buildDeleteCard(session, () => navigate("/login")),
      ]),
  );
  return page;
}
