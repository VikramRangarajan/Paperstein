/**
 * The projects page (`/projects`): every project across the user's teams, with
 * a "group by team" toggle, plus a form to submit a new project to a chosen
 * team.
 */

import { api } from "../../api/client.ts";
import type { MembershipResponse, MyProjectResponse } from "../../api/types.ts";
import { submissionsDisabledReason } from "../config.ts";
import { el, link, type Option, select } from "../dom.ts";
import { buildForm, field, optionalText, trimmed } from "../field.ts";
import type { SessionStore } from "../session.ts";
import { statusBadge } from "../status_label.ts";
import { loadInto } from "../view.ts";

interface ProjectsData {
  projects: MyProjectResponse[];
  teams: MembershipResponse[];
}

/** Submitted and running projects come first, then everything by name. */
function sortProjects(projects: MyProjectResponse[]): MyProjectResponse[] {
  const active = (p: MyProjectResponse): number =>
    p.status === "submitted" || p.status === "running" ? 0 : 1;
  return [...projects].sort((a, b) => active(a) - active(b) || a.name.localeCompare(b.name));
}

/** One project row linking to its detail page. */
function projectRow(project: MyProjectResponse): HTMLElement {
  return el("li", {}, [link(`/projects/${project.id}`, project.name), statusBadge(project.status)]);
}

/** Render the flat (ungrouped) project list. */
function renderFlat(projects: MyProjectResponse[]): Node {
  if (projects.length === 0) {
    return el("p", { class: "empty" }, [
      "No experiments on the slab yet. Submit a paper to raise one.",
    ]);
  }
  return el("ul", { class: "list" }, sortProjects(projects).map(projectRow));
}

/** Render projects grouped under their team's name. */
function renderGrouped(data: ProjectsData): Node {
  if (data.projects.length === 0) {
    return el("p", { class: "empty" }, [
      "No experiments on the slab yet. Submit a paper to raise one.",
    ]);
  }
  const teamName = new Map(data.teams.map((t) => [t.team_id, t.team_name]));
  const byTeam = new Map<string, MyProjectResponse[]>();
  for (const project of data.projects) {
    const bucket = byTeam.get(project.team_id) ?? [];
    bucket.push(project);
    byTeam.set(project.team_id, bucket);
  }
  const groups = [...byTeam.entries()]
    .map(([teamId, projects]) => ({
      teamId,
      name: teamName.get(teamId) ?? "Unknown team",
      projects,
    }))
    .sort((a, b) => a.name.localeCompare(b.name));
  return el(
    "div",
    {},
    groups.map((group) =>
      el("div", { class: "group" }, [
        el("h3", {}, [link(`/teams/${group.teamId}`, group.name)]),
        el("ul", { class: "list" }, sortProjects(group.projects).map(projectRow)),
      ]),
    ),
  );
}

/** Go to an in-app path without a reload (the router listens for popstate). */
function defaultNavigate(path: string): void {
  globalThis.history.pushState({}, "", path);
  globalThis.dispatchEvent(new PopStateEvent("popstate"));
}

/** The disabled-submissions message with its trailing "Home" turned into a link to `/`. */
function homeMessage(reason: string): HTMLElement {
  const suffix = "Home.";
  const text = el("p", {}, []);
  if (reason.endsWith(suffix)) {
    text.append(reason.slice(0, -suffix.length), link("/", "Home"), ".");
  } else {
    text.append(reason);
  }
  return text;
}

/** Build the submit-a-project form; calls `onSubmitted` with the new project's id. */
function buildSubmitForm(
  session: SessionStore,
  teams: MembershipResponse[],
  onSubmitted: (projectId: string) => void,
): HTMLElement {
  const name = field("Project name", "A short name for this reproduction", "", { required: true });
  const sourceRef = field(
    "Paper (arXiv ID or URL)",
    "e.g. 1706.03762 or https://arxiv.org/abs/1706.03762",
  );
  const repoUrl = field("Repository URL", "https://github.com/owner/name");

  const options: Option[] = teams.map((t) => ({ value: t.team_id, label: t.team_name }));
  const teamSelect = select(options, "Choose a team…");
  teamSelect.required = true;
  const teamRow = el("label", { class: "field" }, [el("span", {}, ["Team"]), teamSelect]);

  let createdId = "";
  const form = buildForm([teamRow, name.row, sourceRef.row, repoUrl.row], {
    submitLabel: "Submit project",
    onSubmit: async () => {
      if (teamSelect.value === "") {
        throw new Error("Pick a team.");
      }
      const created = await api.submitProject(session.accessToken, teamSelect.value, {
        name: trimmed(name.input),
        source_ref: optionalText(sourceRef.input),
        repository_url: optionalText(repoUrl.input),
      });
      createdId = created.id;
      return "Project submitted.";
    },
    onDone: () => onSubmitted(createdId),
  });

  const disabledReason = submissionsDisabledReason();
  if (disabledReason !== null) {
    return el("section", { class: "card" }, [
      el("h2", {}, ["Submissions are closed"]),
      el("p", {}, [homeMessage(disabledReason)]),
    ]);
  }

  const body: HTMLElement[] =
    teams.length === 0
      ? [el("p", { class: "hint" }, ["Create a team first (in Account) to submit a project."])]
      : [form];
  return el("section", { class: "card" }, [el("h2", {}, ["Submit a project"]), ...body]);
}

/** Build the projects page. */
export function buildProjectsPage(
  session: SessionStore,
  navigate: (path: string) => void = defaultNavigate,
): HTMLElement {
  const token = session.accessToken;
  const listRegion = el("div", {}, []);
  const submitRegion = el("div", { class: "submit-region" }, []);
  let grouped = false;

  let data: ProjectsData | undefined;
  const load = async (): Promise<ProjectsData> => {
    const [projects, teams] = await Promise.all([api.myProjects(token), api.myTeams(token)]);
    data = { projects, teams };
    return data;
  };
  const renderList = (value: ProjectsData): Node =>
    grouped ? renderGrouped(value) : renderFlat(value.projects);

  // One fetch fills both the list and the submit form.
  const refresh = (): void => {
    void loadInto(
      listRegion,
      async () => {
        const loaded = await load();
        submitRegion.replaceChildren(
          buildSubmitForm(session, loaded.teams, (id) => navigate(`/projects/${id}`)),
        );
        return loaded;
      },
      renderList,
    );
  };

  const toggle = el("button", { type: "button" }, ["Group by team"]);
  toggle.addEventListener("click", () => {
    grouped = !grouped;
    toggle.textContent = grouped ? "Show flat list" : "Group by team";
    // Re-render from the data already loaded; no new request.
    if (data !== undefined) {
      listRegion.replaceChildren(renderList(data));
    }
  });

  const page = el("section", { class: "page" }, [
    el("div", { class: "page-head" }, [el("h1", {}, ["Projects"]), toggle]),
    listRegion,
    el("p", { class: "hint" }, [
      "Looking for other teams' work? ",
      link("/", "Browse public projects"),
    ]),
    submitRegion,
  ]);
  refresh();
  return page;
}
