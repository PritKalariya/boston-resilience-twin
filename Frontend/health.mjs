// The Model health view (#172, #239): how the model is doing, from the daily briefs. Each evening's brief copies
// the monitor workflow's latest 30-day F1 score, surges caught (recall) and fairness gap
// (docs/contracts/agent-brief.md, model_health), and brt-web serves the briefs at /briefs/{date}. The view shows the
// newest brief's numbers in plain words, for a reader who does not know the model's terms, then the same three
// numbers, then the last 30 evenings', then how the loop works. The rules are in insights.mjs, and every text goes
// in with textContent. No line is drawn for an alert or a retrain: those thresholds are #170's. index.html loads
// this module before views.mjs, so it hears the first "view:change".

import {
  briefHealth, healthDates, healthFailure, healthMeta, healthRows, loadHealthBriefs, plainHealth,
} from "./insights.mjs";

const SVG = "http://www.w3.org/2000/svg";
const ICONS = {
  pulse: ["M3 12h4l3-8 4 16 3-8h4"],
};
// How the three numbers are measured (docs/contracts/monitoring-output.md): final labels only, 48 hours after the
// day, and null with "insufficient data" under 5 positives in the window or in either poverty group.
const RULE = "A forecast is graded 48 hours after its day, once that day's 311 labels are final. A surge day is one "
  + "neighborhood on one day. Each number needs at least 5 surge days among the last 30 days' graded forecasts, and "
  + "the fairness gap 5 in each poverty group.";
// The same rule in plain words, for the plain box.
const PLAIN_CHECK = "two days after each day, once its 311 requests are final, that day's forecast is compared with "
  + "them. Each number waits until the last 30 days hold at least 5 graded surges; the fairness one needs 5 in each "
  + "group of neighborhoods.";
// The loop, step by step: the evening run at 18:05 Boston (ADR-041), labels final after 48 hours (the monitoring
// contract), the retrain rule's reasons (retrain-decision.md), the rolling split (ADR-043) and the promotion rule
// (the project spec).
const LOOP = [
  ["Forecast", "Each evening at 6:05 PM: every neighborhood's chance of a surge tomorrow."],
  ["Grade", "48 hours after the day, once its 311 labels are final, each forecast is checked against them."],
  ["Monitor", "Each day: accuracy over 7 and 30 days, the fairness gaps and drift."],
  ["Decide", "The retrain rule reads the check: a falling F1 score, lasting drift or a fairness gap."],
  ["Retrain", "A new model trains on the newest data and is tested on the last 30 graded days."],
  ["Promote", "The new model replaces the current one only if it beats it."],
];
const SKELETON_MS = 180; // as on the other views: a quicker answer only dims the page
const byId = (id) => document.getElementById(id);
const body = byId("health-body");
// loaded: the briefs were read this visit; loading: a read is under way. A failed read is tried again the next
// time the view shows.
const state = {loaded: false, loading: false};

function element(tag, text = "", className = "") {
  const node = document.createElement(tag);
  if (text) node.textContent = text;
  if (className) node.className = className;
  return node;
}

function icon(name, size = 16) {
  const svg = document.createElementNS(SVG, "svg");
  const attributes = {
    "viewBox": "0 0 24 24", "width": size, "height": size, "fill": "none", "stroke": "currentColor",
    "stroke-width": 2, "stroke-linecap": "round", "stroke-linejoin": "round", "aria-hidden": "true",
  };
  for (const [key, value] of Object.entries(attributes)) svg.setAttribute(key, String(value));
  for (const d of ICONS[name]) {
    const path = document.createElementNS(SVG, "path");
    path.setAttribute("d", d);
    svg.append(path);
  }
  return svg;
}

function section(id, title, sub, ...children) {
  const node = element("section", "", "health-section");
  node.setAttribute("aria-labelledby", id);
  const head = element("div", "", "section-head");
  const heading = element("h3", title);
  heading.id = id;
  head.append(heading, element("p", sub, "sub"));
  node.append(head, ...children);
  return node;
}

// In plain words: how the model is doing, from the newest brief, and how a forecast is checked, each line with its
// lead in bold.
function plainBox(brief) {
  const box = element("section", "", "box plain");
  box.setAttribute("aria-labelledby", "health-plain-title");
  const title = element("h3", "In plain words", "eyebrow");
  title.id = "health-plain-title";
  const list = element("ul", "", "plain-list");
  for (const [lead, text] of [["How the model is doing:", plainHealth(brief)], ["How it is checked:", PLAIN_CHECK]]) {
    const item = element("li");
    item.append(element("strong", lead), ` ${text}`);
    list.append(item);
  }
  box.append(title, list);
  return box;
}

// The newest brief's three numbers, each with what it means, or why it has none.
function tilesBox(rows) {
  const box = element("article", "", "box window-box");
  const tiles = element("div", "", "tiles tiles-3");
  for (const row of rows) {
    const node = element("div", "", row.measured ? "tile" : "tile is-unmeasured");
    node.append(element("p", row.title, "tile-title"), element("p", row.value, "tile-value"),
      element("p", row.reason ? `${row.reason}.` : row.about, "tile-detail"));
    tiles.append(node);
  }
  box.append(tiles, element("p", RULE, "box-note"));
  return box;
}

// One row an evening, newest first; the date opens that evening's brief.
function eveningsBox(rows, failed) {
  const box = element("div", "", "box top-box");
  box.append(element("h4", "The last 30 evenings", "box-title"),
    element("p", "Each evening's brief, with the numbers as they stood when it was written.", "box-sub"));
  const table = element("table", "", "top-table health-table");
  table.append(element("caption", "Each evening's brief: the model's F1 score, surges caught and fairness gap over "
    + "its last 30 days, and the model version that made the forecast", "sr-only"));
  const headRow = element("tr");
  for (const [text, className] of [["Forecast for", ""], ["F1 score", "num-col"], ["Surges caught", "num-col"],
    ["Fairness gap", "num-col"], ["Model version", "num-col"]]) {
    const cell = element("th", text, className);
    cell.scope = "col";
    headRow.append(cell);
  }
  const head = element("thead");
  head.append(headRow);
  const list = element("tbody");
  for (const row of rows) {
    const line = element("tr");
    const date = element("td");
    const link = element("a", row.label, "row-link");
    link.href = row.href;
    date.append(link);
    line.append(date, ...row.cells.map((cell) => element("td", cell.text, cell.measured ? "num-col" : "num-col is-quiet")),
      element("td", row.model, "num-col"));
    list.append(line);
  }
  table.append(head, list);
  const wrap = element("div", "", "top-scroll");
  wrap.append(table);
  box.append(wrap);
  if (failed > 0) {
    const which = failed === 1 ? "One evening's brief" : `${failed} evenings' briefs`;
    box.append(element("p", `${which} could not be read, so the table leaves ${failed === 1 ? "it" : "them"} out.`,
      "box-note"));
  }
  return box;
}

function loopBox() {
  const box = element("div", "", "box loop-box");
  const list = element("ol", "", "loop");
  LOOP.forEach(([title, text], index) => {
    const step = element("li", "", "loop-step");
    step.append(element("span", String(index + 1), "loop-number"), element("p", title, "loop-title"),
      element("p", text, "loop-text"));
    list.append(step);
  });
  box.append(list, element("p", "Then the loop starts again with the next evening's forecast. A person reviews "
    + "every recommendation.", "box-note"));
  return box;
}

function render({briefs, failed}) {
  const [latest] = briefs;
  const health = briefHealth(latest);
  const top = element("div", "", "health-top");
  top.append(element("p", healthMeta(latest), "brief-meta"));
  const parts = [top, plainBox(latest)];
  parts.push(section("health-now", "Last 30 days", "Each forecast checked against the 311 requests that came in, "
    + "as the newest brief reports it.", tilesBox(health.rows)));
  parts.push(section("health-evenings", "Evening by evening", "How the numbers moved, one brief a day.",
    eveningsBox(healthRows(briefs), failed)));
  parts.push(section("health-loop", "How the loop works", "From each evening's forecast to a better model, with a "
    + "person in the loop.", loopBox()));
  body.replaceChildren(...parts);
}

function renderEmpty(title, text) {
  const box = element("div", "", "box brief-empty");
  const mark = element("span", "", "empty-icon");
  mark.append(icon("pulse", 24));
  box.append(mark, element("h3", title), element("p", text));
  body.replaceChildren(box);
}

function renderSkeleton() {
  const box = element("div", "", "box brief-skeleton");
  box.setAttribute("aria-hidden", "true");
  for (const size of ["eyebrow", "line", "line", "short"]) box.append(element("span", "", `skel skel-${size}`));
  body.replaceChildren(box);
}

// Reads the last evenings' briefs once a visit, with a skeleton if they are slow.
async function refresh() {
  if (state.loaded || state.loading) return;
  state.loading = true;
  body.setAttribute("aria-busy", "true");
  body.classList.add("is-loading");
  const timer = window.setTimeout(renderSkeleton, SKELETON_MS);
  const found = await loadHealthBriefs(healthDates());
  window.clearTimeout(timer);
  state.loading = false;
  state.loaded = found.ok;
  if (found.ok) {
    render(found);
  } else {
    const {title, text} = healthFailure(found.kind, found.detail);
    renderEmpty(title, text);
  }
  body.removeAttribute("aria-busy");
  body.classList.remove("is-loading");
}

document.addEventListener("view:change", (event) => {
  if (event.detail === "health") refresh();
});
