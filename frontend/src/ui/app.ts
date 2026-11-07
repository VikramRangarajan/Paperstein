/**
 * Assembles the whole demo UI: an identity bar plus one panel per backend
 * route, so every endpoint can be exercised by hand.
 *
 * This is intentionally plain. The point is to prove the wiring end to end —
 * pick a seeded user, create a team, submit a project, read it back, browse the
 * feed, add/search the knowledge base, read a session, and submit an experiment
 * run with an agent token. Styling comes later.
 */

import { api } from "../api/client.ts";
import { clear, el } from "./dom.ts";
import { field, optionalInt, optionalText } from "./field.ts";
import { buildPanel } from "./panel.ts";
import { SessionStore } from "./session.ts";

/** Require a signed-in reference, or throw a message the panel will show. */
function requireAuth(session: SessionStore): string {
  const reference = session.authReference.trim();
  if (reference.length === 0) {
    throw new Error("Set an auth reference first (e.g. alice).");
  }
  return reference;
}

/** Build the identity bar: type/clear the active `X-Auth-Reference`. */
export function buildIdentityBar(session: SessionStore): HTMLElement {
  const input = el("input", {
    type: "text",
    placeholder: "auth reference, e.g. alice",
  });
  input.value = session.authReference;

  const current = el("span", { class: "current" }, []);
  const renderCurrent = (reference: string) => {
    clear(current);
    current.append(reference.length > 0 ? `Signed in as: ${reference}` : "Not signed in");
  };
  renderCurrent(session.authReference);
  session.subscribe(renderCurrent);

  const setButton = el("button", { type: "button" }, ["Set identity"]);
  setButton.addEventListener("click", () => {
    session.setAuthReference(input.value.trim());
  });

  return el("header", { class: "identity" }, [
    el("strong", {}, ["Paperstein dev console"]),
    el("label", { class: "field" }, [el("span", {}, ["Auth reference"]), input]),
    setButton,
    current,
  ]);
}

/** Health panel: no auth needed, proves the API is reachable. */
function healthPanel(): HTMLElement {
  return buildPanel("Health", [], "Check health", () => api.health()).root;
}

/** Feed panel: lists public projects ranked by KB adds. */
function feedPanel(session: SessionStore): HTMLElement {
  return buildPanel("Home feed", [], "Load feed", () => api.getFeed(requireAuth(session))).root;
}

/** Create-team panel. */
function createTeamPanel(session: SessionStore): HTMLElement {
  const name = field("Team name", "My Lab");
  return buildPanel("Create team", [name.row], "Create team", () =>
    api.createTeam(requireAuth(session), { name: name.input.value }),
  ).root;
}

/** Submit-project panel (source ref and/or GitHub URL). */
function submitProjectPanel(session: SessionStore): HTMLElement {
  const teamId = field("Team id");
  const sourceRef = field("Source ref", "https://arxiv.org/abs/1706.03762");
  const repoUrl = field("Repository URL", "https://github.com/owner/name");
  return buildPanel(
    "Submit project",
    [teamId.row, sourceRef.row, repoUrl.row],
    "Submit project",
    () =>
      api.submitProject(requireAuth(session), teamId.input.value, {
        source_ref: optionalText(sourceRef.input),
        repository_url: optionalText(repoUrl.input),
      }),
  ).root;
}

/** List a team's projects. */
function listProjectsPanel(session: SessionStore): HTMLElement {
  const teamId = field("Team id");
  return buildPanel("List team projects", [teamId.row], "List projects", () =>
    api.listTeamProjects(requireAuth(session), teamId.input.value),
  ).root;
}

/** Fetch a single project by id. */
function getProjectPanel(session: SessionStore): HTMLElement {
  const projectId = field("Project id");
  return buildPanel("Get project", [projectId.row], "Get project", () =>
    api.getProject(requireAuth(session), projectId.input.value),
  ).root;
}

/** Read an agent session by id. */
function getSessionPanel(session: SessionStore): HTMLElement {
  const sessionId = field("Session id");
  return buildPanel("Get agent session", [sessionId.row], "Get session", () =>
    api.getSession(requireAuth(session), sessionId.input.value),
  ).root;
}

/** Add a paper to a team's knowledge base (source ref or public project id). */
function addKnowledgePanel(session: SessionStore): HTMLElement {
  const teamId = field("Team id");
  const sourceRef = field("Source ref", "transformer attention");
  const publicProjectId = field("Public project id (instead of source ref)");
  return buildPanel(
    "Add KB paper",
    [teamId.row, sourceRef.row, publicProjectId.row],
    "Add paper",
    () =>
      api.addKnowledgePaper(requireAuth(session), teamId.input.value, {
        source_ref: optionalText(sourceRef.input),
        public_project_id: optionalText(publicProjectId.input),
      }),
  ).root;
}

/** Search a team's knowledge base. */
function searchKnowledgePanel(session: SessionStore): HTMLElement {
  const teamId = field("Team id");
  const query = field("Query", "attention");
  const limit = field("Limit", "20");
  return buildPanel("Search KB", [teamId.row, query.row, limit.row], "Search", () =>
    api.searchKnowledge(requireAuth(session), teamId.input.value, {
      query: query.input.value,
      limit: optionalInt(limit.input),
    }),
  ).root;
}

/** Submit an experiment run via the per-project agent token. */
function submitExperimentPanel(): HTMLElement {
  const agentToken = field("Agent token", "dev-agent-token-bert");
  const projectId = field("Project id");
  const experimentId = field("Experiment id");
  const variant = field("Variant (baseline/fixed)", "baseline");
  return buildPanel(
    "Submit experiment (internal)",
    [agentToken.row, projectId.row, experimentId.row, variant.row],
    "Submit experiment",
    () =>
      api.submitExperiment(agentToken.input.value, {
        project_id: projectId.input.value,
        experiment_id: experimentId.input.value,
        variant: variant.input.value === "fixed" ? "fixed" : "baseline",
      }),
  ).root;
}

/** Build the entire console into a container element. */
export function buildApp(session: SessionStore): HTMLElement {
  return el("main", { class: "app" }, [
    buildIdentityBar(session),
    healthPanel(),
    feedPanel(session),
    createTeamPanel(session),
    submitProjectPanel(session),
    listProjectsPanel(session),
    getProjectPanel(session),
    getSessionPanel(session),
    addKnowledgePanel(session),
    searchKnowledgePanel(session),
    submitExperimentPanel(),
  ]);
}

/** Mount the console into `root` (no-op when root is missing). */
export function mountApp(
  root: HTMLElement | null,
  session: SessionStore = new SessionStore(),
): void {
  if (!root) {
    return;
  }
  clear(root);
  root.append(buildApp(session));
}
