/**
 * The signed-in console: team/project dropdowns and the panels that use them.
 *
 * Only features backed by a real endpoint today are here — no knowledge base,
 * no reports-as-a-feature, no agent-token experiment panel. You pick a team
 * (loaded from `GET /api/me/teams`) and a project (loaded from the team) from
 * dropdowns rather than pasting ids. Creating a team or submitting a project
 * refreshes the relevant dropdown so the new row is immediately selectable.
 */

import { api } from "../api/client.ts";
import type { CurrentUserResponse } from "../api/types.ts";
import { clear, el, type Option, select } from "./dom.ts";
import { field, optionalText } from "./field.ts";
import { buildPanel, runAction } from "./panel.ts";
import { SelectionStore } from "./selection.ts";
import type { SessionStore } from "./session.ts";

/** Require a team selection, or throw a message the panel will surface. */
function requireTeam(selection: SelectionStore): string {
  if (selection.teamIdValue.length === 0) {
    throw new Error("Pick a team first.");
  }
  return selection.teamIdValue;
}

/** Require a project selection, or throw a message the panel will surface. */
function requireProject(selection: SelectionStore): string {
  if (selection.projectIdValue.length === 0) {
    throw new Error("Pick a project first.");
  }
  return selection.projectIdValue;
}

/** Header: who is signed in, and a log-out button. */
function buildHeader(session: SessionStore, user: CurrentUserResponse): HTMLElement {
  const signOut = el("button", { type: "button" }, ["Log out"]);
  signOut.addEventListener("click", () => {
    session.signOut();
  });
  return el("header", { class: "identity" }, [
    el("strong", {}, ["Paperstein dev console"]),
    el("span", { class: "current" }, [`Signed in as ${user.name} (${user.username})`]),
    signOut,
  ]);
}

/**
 * Build the team picker plus the create-team form.
 *
 * The dropdown is (re)loaded from `GET /api/me/teams`; `refreshTeams` is also
 * called after creating a team so the new team appears and is auto-selected.
 */
function buildTeamSection(
  token: string,
  selection: SelectionStore,
): { root: HTMLElement; refreshTeams: (selectId?: string) => Promise<void> } {
  const picker = el("div", { class: "picker" }, []);
  const status = el("span", { class: "status" }, []);

  const refreshTeams = async (selectId?: string): Promise<void> => {
    clear(picker);
    clear(status);
    try {
      const teams = await api.myTeams(token);
      const options: Option[] = teams.map((team) => ({
        value: team.team_id,
        label: `${team.team_name} — ${team.role}`,
      }));
      const dropdown = select(options, "Choose a team…");
      dropdown.addEventListener("change", () => selection.setTeam(dropdown.value));
      if (selectId && options.some((option) => option.value === selectId)) {
        dropdown.value = selectId;
        selection.setTeam(selectId);
      }
      picker.append(dropdown);
      if (teams.length === 0) {
        status.append("You are in no teams yet. Create one below.");
      }
    } catch (error) {
      picker.append(el("p", { class: "error" }, [`Could not load teams. ${String(error)}`]));
    }
  };

  const name = field("New team name", "My Lab");
  const createOutput = el("div", { class: "output" });
  const createButton = el("button", { type: "button" }, ["Create team"]);
  createButton.addEventListener("click", () => {
    void runAction(createOutput, async () => {
      const created = await api.createTeam(token, { name: name.input.value });
      await refreshTeams(created.id);
      return created;
    });
  });

  const root = el("section", { class: "panel" }, [
    el("h2", {}, ["Team"]),
    el("label", { class: "field" }, [el("span", {}, ["Your teams"]), picker]),
    status,
    el("hr", {}, []),
    name.row,
    createButton,
    createOutput,
  ]);
  return { root, refreshTeams };
}

/**
 * Build the project picker plus the submit/list/get panels for the team.
 *
 * The dropdown reloads whenever the selected team changes and after a project
 * is submitted. Get-project reads the currently selected project id.
 */
function buildProjectSection(token: string, selection: SelectionStore): HTMLElement {
  const picker = el("div", { class: "picker" }, []);
  const pickerStatus = el("span", { class: "status" }, []);

  const refreshProjects = async (selectId?: string): Promise<void> => {
    clear(picker);
    clear(pickerStatus);
    if (selection.teamIdValue.length === 0) {
      pickerStatus.append("Pick a team to see its projects.");
      return;
    }
    try {
      const projects = await api.listTeamProjects(token, selection.teamIdValue);
      const options: Option[] = projects.map((project) => ({
        value: project.id,
        label: `${project.name} (${project.status})`,
      }));
      const dropdown = select(options, "Choose a project…");
      dropdown.addEventListener("change", () => selection.setProject(dropdown.value));
      if (selectId && options.some((option) => option.value === selectId)) {
        dropdown.value = selectId;
        selection.setProject(selectId);
      }
      picker.append(dropdown);
      if (projects.length === 0) {
        pickerStatus.append("This team has no projects yet. Submit one below.");
      }
    } catch (error) {
      picker.append(el("p", { class: "error" }, [`Could not load projects. ${String(error)}`]));
    }
  };

  // Reload the project dropdown whenever the team selection changes, and once
  // now so the initial "pick a team" hint renders.
  selection.subscribe(() => {
    void refreshProjects();
  });
  void refreshProjects();

  const projectName = field("Project name", "My Reproduction");
  const sourceRef = field("Source ref", "https://arxiv.org/abs/1706.03762");
  const repoUrl = field("Repository URL", "https://github.com/owner/name");
  const submitOutput = el("div", { class: "output" });
  const submitButton = el("button", { type: "button" }, ["Submit project"]);
  submitButton.addEventListener("click", () => {
    void runAction(submitOutput, async () => {
      const teamId = requireTeam(selection);
      const created = await api.submitProject(token, teamId, {
        name: projectName.input.value,
        source_ref: optionalText(sourceRef.input),
        repository_url: optionalText(repoUrl.input),
      });
      await refreshProjects(created.id);
      return created;
    });
  });

  const getPanel = buildPanel("Get selected project", [], "Get project", () =>
    api.getProject(token, requireProject(selection)),
  );

  return el("section", { class: "panel" }, [
    el("h2", {}, ["Projects"]),
    el("label", { class: "field" }, [el("span", {}, ["Team projects"]), picker]),
    pickerStatus,
    el("hr", {}, []),
    el("h3", {}, ["Submit a project to the selected team"]),
    projectName.row,
    sourceRef.row,
    repoUrl.row,
    submitButton,
    submitOutput,
    el("hr", {}, []),
    getPanel.root,
  ]);
}

/** Feed panel: public projects across all teams. */
function buildFeedPanel(token: string): HTMLElement {
  return buildPanel("Public feed", [], "Load feed", () => api.getFeed(token)).root;
}

/** Health panel: no auth needed. */
function buildHealthPanel(): HTMLElement {
  return buildPanel("Health", [], "Check health", () => api.health()).root;
}

/** Session panel: fetch an agent session by id (no list endpoint exists). */
function buildSessionPanel(token: string): HTMLElement {
  const sessionId = field("Session id");
  return buildPanel("Get agent session", [sessionId.row], "Get session", () =>
    api.getSession(token, sessionId.input.value),
  ).root;
}

/**
 * Build the whole console for a signed-in user and kick off the initial loads.
 *
 * Returns the root element; the team dropdown is populated asynchronously, so
 * callers (and tests) can await nothing — the first render shows a loading
 * picker that fills in.
 */
export function buildConsole(session: SessionStore, user: CurrentUserResponse): HTMLElement {
  const token = session.accessToken;
  const selection = new SelectionStore();
  const team = buildTeamSection(token, selection);
  void team.refreshTeams();

  return el("main", { class: "app" }, [
    buildHeader(session, user),
    buildHealthPanel(),
    buildFeedPanel(token),
    team.root,
    buildProjectSection(token, selection),
    buildSessionPanel(token),
  ]);
}
