/**
 * Rendering of experiment results and the paper analysis on the project page.
 * Everything is built with `el` (textContent), never innerHTML.
 */

import type { Experiment, ExperimentRun, RunVariant } from "../../api/types.ts";
import { el } from "../dom.ts";
import { formatNumber, humanise } from "../format.ts";

/** The most recent run of `variant`, or undefined (runs are oldest first). */
function latestRun(runs: ExperimentRun[], variant: RunVariant): ExperimentRun | undefined {
  return runs.filter((run) => run.variant === variant).at(-1);
}

/** The most recent succeeded run of `variant`, or undefined. */
function latestSucceeded(runs: ExperimentRun[], variant: RunVariant): ExperimentRun | undefined {
  return runs.filter((run) => run.variant === variant && run.status === "succeeded").at(-1);
}

/** A table cell for a metric value, or "—" when absent. */
function metricCell(value: number | undefined): HTMLElement {
  return value === undefined
    ? el("td", { class: "muted" }, ["—"])
    : el("td", {}, [formatNumber(value)]);
}

/** A table cell for a run variant, adding the latest run's status when it did not succeed. */
function runCell(experiment: Experiment, variant: RunVariant, metric: string): HTMLElement {
  const cell = metricCell(latestSucceeded(experiment.runs, variant)?.metrics[metric]);
  const latest = latestRun(experiment.runs, variant);
  if (latest !== undefined && latest.status !== "succeeded") {
    cell.append(" ", el("small", { class: "run-status" }, [`(latest run: ${latest.status})`]));
  }
  return cell;
}

/** Fixed minus paper ("+0.003" / "-0.013"), or "—" when either is missing. */
function deltaCell(experiment: Experiment, metric: string): HTMLElement {
  const paper = experiment.paper_metrics[metric];
  const fixed = latestSucceeded(experiment.runs, "fixed")?.metrics[metric];
  if (paper === undefined || fixed === undefined) {
    return el("td", { class: "muted" }, ["—"]);
  }
  const delta = Number((fixed - paper).toFixed(4));
  return el("td", { class: "delta" }, [`${delta > 0 ? "+" : ""}${formatNumber(delta)}`]);
}

/** The paper's metric names first, then any other metric present in the runs. */
function metricNames(experiment: Experiment): string[] {
  const names = new Set(Object.keys(experiment.paper_metrics));
  for (const run of experiment.runs) {
    for (const name of Object.keys(run.metrics)) {
      names.add(name);
    }
  }
  return [...names];
}

/** The reproduced / not reproduced / pending badge. */
function reproducedBadge(reproduced: boolean | null): HTMLElement {
  if (reproduced === null) {
    return el("span", { class: "badge pending" }, ["pending · waiting for lightning"]);
  }
  return reproduced
    ? el("span", { class: "badge reproduced" }, ["reproduced · It's alive!"])
    : el("span", { class: "badge not-reproduced" }, ["not reproduced · flatlined"]);
}

/**
 * Metrics table: rows are metrics; columns are Paper, Baseline, Fixed, and the
 * Fixed − Paper difference. Paper and the difference are hidden when the
 * experiment has no paper metrics.
 */
function metricsTable(experiment: Experiment): HTMLElement {
  const hasPaper = Object.keys(experiment.paper_metrics).length > 0;
  const rows = metricNames(experiment).map((name) =>
    el("tr", {}, [
      el("th", {}, [name]),
      ...(hasPaper ? [metricCell(experiment.paper_metrics[name])] : []),
      runCell(experiment, "baseline", name),
      runCell(experiment, "fixed", name),
      ...(hasPaper ? [deltaCell(experiment, name)] : []),
    ]),
  );
  const labels = hasPaper
    ? ["Metric", "Paper", "Baseline", "Fixed", "Fixed − Paper"]
    : ["Metric", "Baseline", "Fixed"];
  const head = el(
    "tr",
    {},
    labels.map((label) => el("th", {}, [label])),
  );
  return el("table", { class: "metrics" }, [el("thead", {}, [head]), el("tbody", {}, rows)]);
}

/** Collapsible hyperparameters block. */
function hyperparameters(experiment: Experiment): HTMLElement {
  const entries = Object.entries(experiment.hyperparameters);
  const body =
    entries.length === 0
      ? el("p", { class: "muted" }, ["None recorded."])
      : renderValue(experiment.hyperparameters);
  return el("details", { class: "hyperparameters" }, [
    el("summary", {}, ["Hyperparameters"]),
    body,
  ]);
}

/** One experiment block. */
function renderExperiment(experiment: Experiment): HTMLElement {
  const children: Array<HTMLElement> = [
    el("h3", {}, [`#${experiment.number} ${experiment.name}`]),
    reproducedBadge(experiment.reproduced),
  ];
  if (!experiment.config_found) {
    children.push(el("p", { class: "muted" }, ["No config found for this experiment."]));
  }
  children.push(metricsTable(experiment), hyperparameters(experiment));
  return el("div", { class: "experiment" }, children);
}

/** The Results section: one block per experiment. */
export function renderResults(experiments: Experiment[]): HTMLElement {
  const body =
    experiments.length === 0
      ? [el("p", { class: "empty" }, ["No experiments yet."])]
      : experiments.map(renderExperiment);
  return el("section", { class: "card results" }, [el("h2", {}, ["Results"]), ...body]);
}

/** Render any JSON value readably: text, lists, and nested definition lists. */
export function renderValue(value: unknown): HTMLElement {
  if (Array.isArray(value)) {
    return el(
      "ul",
      {},
      value.map((item) => el("li", {}, [renderValue(item)])),
    );
  }
  if (value !== null && typeof value === "object") {
    const children = Object.entries(value).flatMap(([key, child]) => [
      el("dt", {}, [key]),
      el("dd", {}, [renderValue(child)]),
    ]);
    return el("dl", {}, children);
  }
  return el("span", {}, [value === null ? "—" : String(value)]);
}

/** The Analysis section: top-level keys as headings. */
export function renderAnalysis(analysis: Record<string, unknown>): HTMLElement {
  const blocks = Object.entries(analysis).flatMap(([key, value]) => [
    el("h3", {}, [humanise(key)]),
    renderValue(value),
  ]);
  return el("section", { class: "card analysis" }, [el("h2", {}, ["Analysis"]), ...blocks]);
}
