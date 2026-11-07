/**
 * The account page (`/account`): profile (view + edit display name), change
 * password, delete account, and team management (list my teams, create a team,
 * each team linking to its detail page). Grouped here because it is all about
 * the user's identity and permissions.
 */

import { api } from "../../api/client.ts";
import type { CurrentUserResponse, MembershipResponse } from "../../api/types.ts";
import { clear, el, link } from "../dom.ts";
import { field } from "../field.ts";
import type { SessionStore } from "../session.ts";
import { loadInto, runMutation } from "../view.ts";

/** Profile card: show identity, edit display name. */
function buildProfileCard(session: SessionStore, user: CurrentUserResponse): HTMLElement {
  const status = el("div", { class: "output" });
  const name = field("Display name", "", user.name);
  const save = el("button", { type: "button" }, ["Save name"]);
  save.addEventListener("click", () => {
    void runMutation(status, async () => {
      const updated = await api.updateProfile(session.accessToken, { name: name.input.value });
      session.signIn(session.accessToken, updated);
    });
  });
  return el("section", { class: "card" }, [
    el("h2", {}, ["Profile"]),
    el("p", { class: "muted" }, [`Username: ${user.username} (cannot be changed)`]),
    name.row,
    save,
    status,
  ]);
}

/** Change-password card. */
function buildPasswordCard(session: SessionStore): HTMLElement {
  const status = el("div", { class: "output" });
  const current = field("Current password", "");
  current.input.type = "password";
  const next = field("New password (min 8)", "");
  next.input.type = "password";
  const change = el("button", { type: "button" }, ["Change password"]);
  change.addEventListener("click", () => {
    void runMutation(
      status,
      async () =>
        api.changePassword(session.accessToken, {
          current_password: current.input.value,
          new_password: next.input.value,
        }),
      () => {
        current.input.value = "";
        next.input.value = "";
        status.append(el("p", { class: "status" }, ["Password changed."]));
      },
    );
  });
  return el("section", { class: "card" }, [
    el("h2", {}, ["Change password"]),
    current.row,
    next.row,
    change,
    status,
  ]);
}

/** Delete-account card (blocked by the backend while leading a team → 409). */
function buildDeleteCard(session: SessionStore, onDeleted: () => void): HTMLElement {
  const status = el("div", { class: "output" });
  const confirm = el("input", { type: "checkbox" });
  const button = el("button", { type: "button", class: "danger" }, ["Delete my account"]);
  button.addEventListener("click", () => {
    if (!confirm.checked) {
      clear(status);
      status.append(el("p", { class: "error" }, ["Tick the confirm box to delete."]));
      return;
    }
    void runMutation(
      status,
      async () => {
        await api.deleteAccount(session.accessToken);
        session.signOut();
      },
      onDeleted,
    );
  });
  return el("section", { class: "card" }, [
    el("h2", {}, ["Delete account"]),
    el("p", { class: "hint" }, ["You must leave or delete any teams you lead first."]),
    el("label", { class: "inline" }, [confirm, el("span", {}, [" Confirm delete"])]),
    button,
    status,
  ]);
}

/** Teams card: list my teams (link to detail) and create a new team. */
function buildTeamsCard(session: SessionStore): HTMLElement {
  const token = session.accessToken;
  const listRegion = el("div", {}, []);
  const createStatus = el("div", { class: "output" });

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

  const name = field("New team name", "My Lab");
  const create = el("button", { type: "button" }, ["Create team"]);
  create.addEventListener("click", () => {
    void runMutation(
      createStatus,
      async () => {
        await api.createTeam(token, { name: name.input.value });
      },
      () => {
        name.input.value = "";
        refresh();
      },
    );
  });

  refresh();
  return el("section", { class: "card" }, [
    el("h2", {}, ["Teams"]),
    listRegion,
    el("hr", {}, []),
    name.row,
    create,
    createStatus,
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
