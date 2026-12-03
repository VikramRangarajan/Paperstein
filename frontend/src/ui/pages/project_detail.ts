/**
 * The project detail page (`/projects/:id`): the project's status and results,
 * plus edit (name/visibility) and delete controls. Edit/delete are leader-only
 * on the backend; a non-leader simply gets a 403 shown inline.
 */

import { api } from "../../api/client.ts";
import type { ProjectDetailResponse, Visibility } from "../../api/types.ts";
import { clear, el, type Option, select } from "../dom.ts";
import { field } from "../field.ts";
import type { SessionStore } from "../session.ts";
import { loadInto, runMutation } from "../view.ts";

/** A labelled read-only detail row (value rendered as text). */
function detailRow(label: string, value: string): HTMLElement {
  return el("div", { class: "detail-row" }, [
    el("span", { class: "detail-label" }, [label]),
    el("span", {}, [value]),
  ]);
}

/** Render the read-only facts of a project. */
function renderFacts(project: ProjectDetailResponse): HTMLElement {
  const rows: HTMLElement[] = [
    detailRow("Name", project.name),
    detailRow("Status", project.status),
    detailRow("Visibility", project.visibility),
    detailRow("Repo URL", project.repo_url ?? "—"),
  ];
  if (project.repository_reference !== null) {
    rows.push(detailRow("Source repo", project.repository_reference.host_url));
  }
  if (project.activity !== null) {
    rows.push(detailRow("Activity", project.activity));
  }
  if (project.transcript_path !== null) {
    rows.push(detailRow("Transcript", project.transcript_path));
  }
  if (project.error_message !== null) {
    rows.push(detailRow("Error", project.error_message));
  }
  if (project.rejection_reason !== null) {
    rows.push(detailRow("Rejected", project.rejection_reason));
  }
  if (project.report !== null) {
    rows.push(detailRow("Report", project.report.summary));
  }
  if (project.fix_records !== null && project.fix_records.length > 0) {
    rows.push(
      el("div", { class: "detail-row" }, [
        el("span", { class: "detail-label" }, ["Fixes"]),
        el(
          "ul",
          {},
          project.fix_records.map((f) => el("li", {}, [`${f.category}: ${f.summary}`])),
        ),
      ]),
    );
  }
  return el("section", { class: "card" }, [el("h2", {}, ["Details"]), ...rows]);
}

/** Build the edit form (name + visibility) and the delete control. */
function buildManage(
  session: SessionStore,
  project: ProjectDetailResponse,
  onChanged: () => void,
  goToProjects: () => void,
): HTMLElement {
  const token = session.accessToken;
  const status = el("div", { class: "output" });

  const name = field("Name", "", project.name);
  const visibilityOptions: Option[] = [
    { value: "private", label: "private" },
    { value: "public", label: "public" },
  ];
  const visibility = select(visibilityOptions);
  // Default the dropdown to the project's current visibility, not the first
  // option, so loading the page reflects the real stored value.
  visibility.value = project.visibility;
  const visibilityRow = el("label", { class: "field" }, [
    el("span", {}, ["Visibility"]),
    visibility,
  ]);

  const save = el("button", { type: "button" }, ["Save changes"]);
  save.addEventListener("click", () => {
    void runMutation(
      status,
      async () => {
        await api.updateProject(token, project.id, {
          name: name.input.value,
          visibility: visibility.value as Visibility,
        });
      },
      onChanged,
    );
  });

  const confirm = el("input", { type: "checkbox", id: "confirm-delete" });
  const deleteButton = el("button", { type: "button", class: "danger" }, ["Delete project"]);
  deleteButton.addEventListener("click", () => {
    if (!confirm.checked) {
      clear(status);
      status.append(el("p", { class: "error" }, ["Tick the confirm box to delete."]));
      return;
    }
    void runMutation(status, async () => api.deleteProject(token, project.id), goToProjects);
  });

  return el("section", { class: "card" }, [
    el("h2", {}, ["Manage (team leaders only)"]),
    name.row,
    visibilityRow,
    save,
    el("hr", {}, []),
    el("label", { class: "inline" }, [confirm, el("span", {}, [" Confirm delete"])]),
    deleteButton,
    status,
  ]);
}

/** Build the project detail page for the given project id. */
export function buildProjectDetailPage(
  session: SessionStore,
  projectId: string,
  navigate: (path: string) => void,
): HTMLElement {
  const region = el("div", {}, []);
  const page = el("section", { class: "page" }, [el("h1", {}, ["Project"]), region]);

  const render = (): void => {
    void loadInto(
      region,
      () => api.getProject(session.accessToken, projectId),
      (project) =>
        el("div", {}, [
          renderFacts(project),
          buildManage(session, project, render, () => navigate("/projects")),
        ]),
    );
  };
  render();
  return page;
}
