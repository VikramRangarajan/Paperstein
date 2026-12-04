/**
 * The project detail page (`/projects/:id`): the project's status and results,
 * plus edit (name/visibility) and delete controls. Edit/delete are leader-only
 * on the backend; a non-leader simply gets a 403 shown inline.
 */

import { ApiError, api } from "../../api/client.ts";
import type { ProjectDetailResponse, Visibility } from "../../api/types.ts";
import { clear, el, externalLink, type Option, select } from "../dom.ts";
import { field } from "../field.ts";
import type { SessionStore } from "../session.ts";
import { statusBadge } from "../status_label.ts";
import { errorMessage, loadInto, runMutation } from "../view.ts";
import { renderAnalysis, renderResults } from "./results.ts";

/** A labelled read-only detail row (value rendered as text). */
function detailRow(label: string, value: string | HTMLElement): HTMLElement {
  return el("div", { class: "detail-row" }, [
    el("span", { class: "detail-label" }, [label]),
    typeof value === "string" ? el("span", {}, [value]) : value,
  ]);
}

/** Experiment names for report ids (falls back to the id when unknown). */
function experimentNames(ids: string[], project: ProjectDetailResponse): string {
  const names = new Map(project.experiments.map((e) => [e.id, e.name]));
  return ids.length === 0 ? "—" : ids.map((id) => names.get(id) ?? id).join(", ");
}

/** Render the read-only facts of a project. */
function renderFacts(project: ProjectDetailResponse): HTMLElement {
  const rows: HTMLElement[] = [
    detailRow("Name", project.name),
    detailRow("Status", statusBadge(project.status)),
    detailRow("Visibility", project.visibility),
    detailRow("Paper", externalLink(project.paper_source_ref)),
    detailRow("Repo URL", project.repo_url === null ? "—" : externalLink(project.repo_url)),
  ];
  if (project.repository_reference !== null) {
    rows.push(detailRow("Source repo", project.repository_reference.host_url));
  }
  // The activity line is only meaningful while the agent is still working.
  const inProgress = project.status === "submitted" || project.status === "running";
  if (inProgress && project.activity !== null) {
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
    rows.push(
      detailRow("Report", project.report.summary),
      detailRow("Reproduced", experimentNames(project.report.reproduced, project)),
      detailRow("Not reproduced", experimentNames(project.report.not_reproduced, project)),
    );
    if (project.report.repo_url !== null) {
      rows.push(detailRow("Report repo", externalLink(project.report.repo_url)));
    }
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

/** A "Show transcript" button that fetches the transcript only on click. */
function buildTranscript(session: SessionStore, projectId: string): HTMLElement {
  const output = el("div", { class: "output" });
  const button = el("button", { type: "button" }, ["Show transcript"]);
  button.addEventListener("click", () => {
    clear(output);
    void api
      .getTranscript(session.accessToken, projectId)
      .then((transcript) => {
        output.append(el("pre", { class: "transcript" }, [transcript.content]));
        if (transcript.truncated) {
          output.append(el("p", { class: "muted" }, ["Transcript truncated."]));
        }
      })
      .catch((error: unknown) => {
        output.append(
          el("p", { class: "error" }, [
            error instanceof ApiError && error.status === 403
              ? "Only team members can view the transcript."
              : errorMessage(error),
          ]),
        );
      });
  });
  return el("section", { class: "card" }, [el("h2", {}, ["Transcript"]), button, output]);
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
  const reload = el("button", { type: "button", class: "small" }, ["Reload"]);
  const page = el("section", { class: "page" }, [el("h1", {}, ["Project"]), reload, region]);

  const render = (): void => {
    void loadInto(
      region,
      () => api.getProject(session.accessToken, projectId),
      (project) =>
        el("div", {}, [
          renderFacts(project),
          renderResults(project.experiments),
          ...(project.analysis === null ? [] : [renderAnalysis(project.analysis)]),
          ...(project.transcript_path === null ? [] : [buildTranscript(session, project.id)]),
          buildManage(session, project, render, () => navigate("/projects")),
        ]),
    );
  };
  reload.addEventListener("click", render);
  render();
  return page;
}
