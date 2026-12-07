// The Brief view (#172, #239): the agent's brief for the date the map shows (docs/contracts/agent-brief.md), from
// brt-web's /briefs/{date}: first in plain words, for a reader who does not know the model's terms; then its text,
// with each number tied to the claims that give its source; the flagged neighborhoods with the inputs the brief
// names (associations, never causes); the model health it copied; and the table of its claims. The rules are in
// insights.mjs, and every text goes in with textContent. A brief loads only while this view shows. index.html loads
// this module before map.mjs, so it hears the first "forecast:render".

import {LEVEL_COLORS, dateLabel, isDate} from "./forecast.mjs";
import {
  UNCLAIMED_TIP, briefCards, briefCheck, briefFailure, briefHealth, briefMeta, briefMismatch,
  briefSegments, claimRows, claimTip, inputTip, loadBrief, plainBrief,
} from "./insights.mjs";

const SVG = "http://www.w3.org/2000/svg";
const ICONS = {
  ok: ["M20 6L9 17l-5-5"],
  warn: ["M12 9v4M12 17h.01", "M10.3 3.9L1.8 18a2 2 0 0 0 1.7 3h17a2 2 0 0 0 1.7-3L13.7 3.9a2 2 0 0 0-3.4 0z"],
  page: ["M14 3H7a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8z", "M14 3v5h5", "M9 13h6M9 17h4"],
};
const STILL = window.matchMedia("(prefers-reduced-motion: reduce)");
const SKELETON_MS = 180; // as on the map: a quicker answer only dims the page
const byId = (id) => document.getElementById(id);
const page = byId("view-brief");
const body = byId("brief-body");
// detail: the map's last "forecast:render"; drawn: the one this view shows; focus: move focus to the title once a
// date this view asked for is drawn.
const state = {detail: null, drawn: null, request: 0, tips: 0, focus: false};

function element(tag, text = "", className = "") {
  const node = document.createElement(tag);
  if (text) node.textContent = text;
  if (className) node.className = className;
  return node;
}

function button(text, className) {
  const node = element("button", text, className);
  node.type = "button";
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

// The one hover card, placed by the number or input under the pointer or the keyboard. A screen reader gets the
// same lines as the target's description, so the card itself is hidden from it.
const pop = element("div", "", "pop");
pop.hidden = true;
pop.setAttribute("aria-hidden", "true");
document.body.append(pop);

function showPop(target, lines) {
  pop.replaceChildren(...lines.map(({text, strong}) => element(strong ? "strong" : "span", text)));
  pop.hidden = false;
  const box = target.getBoundingClientRect();
  const {offsetWidth: width, offsetHeight: height} = pop;
  const left = Math.min(Math.max(8, box.left + box.width / 2 - width / 2), window.innerWidth - width - 8);
  const below = box.bottom + 8 + height <= window.innerHeight - 8;
  pop.style.left = `${Math.round(left)}px`;
  pop.style.top = `${Math.round(below ? box.bottom + 8 : box.top - height - 8)}px`;
}

function hidePop() {
  pop.hidden = true;
}

// Gives a target its hover card and a screen reader the same lines as its description. Returns the hidden node
// that holds them, for the caller to place beside the target.
function withTip(target, lines) {
  const said = element("span", lines.map(({text}) => (/[.?!]$/.test(text) ? text : `${text}.`)).join(" "));
  said.id = `brief-tip-${++state.tips}`;
  said.hidden = true;
  target.setAttribute("aria-describedby", said.id);
  target.addEventListener("mouseenter", () => showPop(target, lines));
  target.addEventListener("focus", () => showPop(target, lines));
  target.addEventListener("mouseleave", hidePop);
  target.addEventListener("blur", hidePop);
  return said;
}

// A number in the text and its rows in the table light up together.
function light(ids, on) {
  for (const id of ids) byId(`claim-${id}`)?.classList.toggle("is-lit", on);
  for (const ref of body.querySelectorAll(".ref-claim")) {
    if (ref.dataset.claims.split(" ").some((id) => ids.includes(id))) ref.classList.toggle("is-lit", on);
  }
}

// A click on a number brings its rows into view and flashes them.
function pointAt(ids) {
  const rows = ids.map((id) => byId(`claim-${id}`)).filter(Boolean);
  rows[0]?.scrollIntoView({block: "center", behavior: STILL.matches ? "auto" : "smooth"});
  for (const row of rows) {
    row.classList.remove("is-flash");
    void row.offsetWidth;
    row.classList.add("is-flash");
  }
}

function sectionHead(id, title, sub) {
  const head = element("div", "", "section-head");
  const heading = element("h3", title);
  heading.id = id;
  head.append(heading, element("p", sub, "sub"));
  return head;
}

// In plain words: what the brief says, for a reader who does not know the model's terms, one line each with its
// lead in bold. insights.mjs's plainBrief writes the lines from the brief's own numbers.
function plainBox(lines) {
  const box = element("section", "", "box plain");
  box.setAttribute("aria-labelledby", "brief-plain-title");
  const title = element("h3", "In plain words", "eyebrow");
  title.id = "brief-plain-title";
  const list = element("ul", "", "plain-list");
  for (const {lead, text} of lines) {
    const item = element("li");
    item.append(element("strong", lead), ` ${text}`);
    list.append(item);
  }
  box.append(title, list);
  return box;
}

// The agent's text as written, each number a button: its hover says where it comes from, and a click finds it in
// the table. An input's column name gets its words.
function textBox(brief, rows) {
  const byClaim = new Map(rows.map((row) => [row.id, row]));
  const text = element("p", "", "brief-text");
  for (const segment of briefSegments(brief.text, brief.claims)) {
    if (segment.kind === "text") {
      text.append(segment.text);
      continue;
    }
    const ref = button(segment.text, `ref ref-${segment.kind}`);
    let lines = UNCLAIMED_TIP;
    if (segment.kind === "term") lines = inputTip(segment.feature, brief.forecast_date);
    if (segment.kind === "claim") {
      lines = claimTip(segment.ids.map((id) => byClaim.get(id)));
      ref.dataset.claims = segment.ids.join(" ");
      ref.addEventListener("click", () => pointAt(segment.ids));
      for (const [type, on] of [["mouseenter", true], ["focus", true], ["mouseleave", false], ["blur", false]]) {
        ref.addEventListener(type, () => light(segment.ids, on));
      }
    }
    text.append(ref, withTip(ref, lines));
  }
  const box = element("section", "", "box brief-text-box");
  box.setAttribute("aria-labelledby", "brief-text-title");
  const title = element("h3", "What the agent wrote", "eyebrow");
  title.id = "brief-text-title";
  const hint = element("p", "Each underlined number has a source. Point at it, or tab to it, to see the source; "
    + "click it to find its row in the table below.", "hint");
  box.append(title, text, hint);
  return box;
}

// The model health the brief copied: each value as its text shows it, or "Not measured yet" and why.
function healthBox(brief) {
  const {rows, shared} = briefHealth(brief);
  const box = element("section", "", "box brief-health");
  box.setAttribute("aria-labelledby", "brief-health-title");
  const title = element("h3", "Model health", "eyebrow");
  title.id = "brief-health-title";
  const list = element("ul", "", "health-list");
  for (const row of rows) {
    const item = element("li", "", row.measured ? "health-row" : "health-row is-unmeasured");
    item.append(element("p", row.title, "health-title"), element("p", row.value, "health-number"),
      element("p", row.about, "health-about"));
    if (row.reason) item.append(element("p", `${row.reason}.`, "health-reason"));
    list.append(item);
  }
  box.append(title, element("p", "As the latest monitoring check gave it when the brief was written.", "sub"), list);
  if (shared) box.append(element("p", `${shared}.`, "health-shared"));
  return box;
}

function flagCard(card, index, date, tick) {
  const box = element("article", "", "box flag-card rise");
  box.style.setProperty("--i", String(index));
  const head = element("div", "", "flag-head");
  head.append(element("h4", card.unit, "card-name"), element("span", "Flagged", "chip level-2"));
  const value = element("p", "", "card-value");
  value.append(element("strong", card.text), " chance of a surge");
  const track = element("span", "", "bar");
  track.setAttribute("aria-hidden", "true");
  track.style.setProperty("--i", String(index));
  track.style.setProperty("--tick", String(tick));
  const fill = element("span", "", "bar-fill");
  fill.style.setProperty("--share", String(card.share));
  fill.style.background = LEVEL_COLORS[2];
  track.append(fill, element("span", "", "bar-tick"));
  const list = element("ul", "", "inputs");
  list.setAttribute("aria-label", `Inputs that go with ${card.unit}'s flag`);
  for (const input of card.inputs) {
    const item = element("li", "", "input");
    const words = button(input.words, "ref ref-input");
    item.append(words, withTip(words, inputTip(input.feature, date)), element("span", input.value, "input-value"));
    list.append(item);
  }
  if (card.inputs.length === 0) list.append(element("li", "The brief names no input with this flag.", "input-none"));
  box.append(head, value, track, element("p", "Goes with the flag, not a cause", "eyebrow"), list);
  return box;
}

function flaggedSection(brief, forecast) {
  const section = element("section", "", "brief-section");
  section.setAttribute("aria-labelledby", "brief-flagged-title");
  section.append(sectionHead("brief-flagged-title", "Flagged neighborhoods",
    "With each flag, the inputs the brief names. They go with the flag in the model's data; they are not its causes."));
  const cards = briefCards(brief, forecast);
  if (cards.length === 0) {
    section.append(element("p", "Nothing is flagged for this date, so the brief names no inputs.", "box box-empty"));
    return section;
  }
  const grid = element("div", "", "brief-cards");
  grid.append(...cards.map((card, index) => flagCard(card, index, brief.forecast_date, forecast.tick)));
  section.append(grid);
  return section;
}

// The claims: one row each, lit with its number in the text.
function claimsSection(brief, rows) {
  const section = element("section", "", "brief-section");
  section.setAttribute("aria-labelledby", "brief-claims-title");
  const check = briefCheck(rows, briefSegments(brief.text, brief.claims));
  const status = element("p", "", check.ok ? "check" : "check is-bad");
  status.append(icon(check.ok ? "ok" : "warn"), element("span", check.lines.join(" ")));
  // The roles keep it a table for a screen reader on a phone, where styles.css stacks each row into a block.
  const table = element("table", "", "claims");
  table.setAttribute("role", "table");
  table.append(element("caption", "The brief's claims: each number in its text, its exact value, what it is, and "
    + "the file and column it comes from", "sr-only"));
  const headRow = element("tr");
  headRow.setAttribute("role", "row");
  for (const [label, className] of [["Claim", ""], ["In the text", "num-col"], ["Exact value", "num-col"],
    ["What it is", ""], ["Source", ""]]) {
    const cell = element("th", label, className);
    cell.scope = "col";
    cell.setAttribute("role", "columnheader");
    headRow.append(cell);
  }
  const head = element("thead");
  head.setAttribute("role", "rowgroup");
  head.append(headRow);
  const tableBody = element("tbody");
  tableBody.setAttribute("role", "rowgroup");
  for (const row of rows) {
    const line = element("tr");
    line.id = `claim-${row.id}`;
    line.setAttribute("role", "row");
    const shown = element("td", "", "num-col claim-in-text");
    shown.append(element("span", row.display, "claim-shown"));
    if (!row.inText) shown.append(element("span", "Not in the text", "chip level-2"));
    const source = element("td", "", "claim-from");
    source.append(element("span", row.source, row.kind === "other" ? "claim-source is-bad" : "claim-source"),
      element("span", `${row.path} · ${row.field}`, "claim-path"));
    line.append(element("td", row.id, "claim-id"), shown, element("td", row.value, "num-col claim-exact"),
      element("td", row.what, "claim-what"), source);
    for (const cell of line.children) cell.setAttribute("role", "cell");
    line.addEventListener("mouseenter", () => light([row.id], true));
    line.addEventListener("mouseleave", () => light([row.id], false));
    tableBody.append(line);
  }
  table.append(head, tableBody);
  const wrap = element("div", "", "box table-box");
  wrap.append(table);
  section.append(sectionHead("brief-claims-title", "Where each number comes from",
    "Each number in the text is a claim: its exact value, what it is, and the file and column it comes from, so "
    + "a check can compare the two."), status, wrap);
  return section;
}

function renderBrief(brief, forecast) {
  const rows = claimRows(brief);
  const parts = [];
  parts.push(element("p", briefMeta(brief), "brief-meta"));
  const mismatch = briefMismatch(brief, forecast);
  if (mismatch) parts.push(element("p", mismatch, "brief-warn"));
  parts.push(plainBox(plainBrief(brief, forecast)));
  const top = element("div", "", "brief-grid");
  top.append(textBox(brief, rows), healthBox(brief));
  parts.push(top, flaggedSection(brief, forecast), claimsSection(brief, rows));
  body.replaceChildren(...parts);
}

// No brief to show, and why.
function renderEmpty(title, text) {
  const box = element("div", "", "box brief-empty");
  const mark = element("span", "", "empty-icon");
  mark.append(icon("page", 24));
  box.append(mark, element("h3", title), element("p", text));
  body.replaceChildren(box);
}

function renderSkeleton() {
  const box = element("div", "", "box brief-skeleton");
  box.setAttribute("aria-hidden", "true");
  for (const size of ["eyebrow", "line", "line", "line", "short"]) box.append(element("span", "", `skel skel-${size}`));
  body.replaceChildren(box);
}

// After a date this view asked for, focus goes to the view's title, at the top.
function settle() {
  body.removeAttribute("aria-busy");
  body.classList.remove("is-loading");
  if (!state.focus) return;
  state.focus = false;
  page.scrollTop = 0;
  byId("brief-title").focus({preventScroll: true});
}

// Shows the brief for the map's date, once per date: none without a forecast, else the brief file or why not.
async function refresh() {
  const {detail} = state;
  if (!detail || state.drawn === detail) return;
  state.drawn = detail;
  const request = ++state.request;
  hidePop();
  if (!detail.forecast) {
    const title = isDate(detail.date) ? `No brief for ${dateLabel(detail.date)}` : "No brief to show";
    renderEmpty(title, `${detail.message} The agent writes the brief after the forecast.`);
    settle();
    return;
  }
  body.setAttribute("aria-busy", "true");
  body.classList.add("is-loading");
  const timer = window.setTimeout(() => {
    if (request === state.request) renderSkeleton();
  }, SKELETON_MS);
  const result = await loadBrief(detail.date);
  window.clearTimeout(timer);
  if (request !== state.request) return;
  if (result.ok) {
    renderBrief(result.brief, detail.forecast);
  } else {
    const {title, text} = briefFailure(result.kind, detail.date, result.detail);
    renderEmpty(title, text);
  }
  settle();
}

document.addEventListener("forecast:render", (event) => {
  state.detail = event.detail;
  if (document.body.dataset.tab === "brief") refresh();
});
document.addEventListener("view:change", (event) => {
  hidePop();
  if (event.detail === "brief") refresh();
});
page.addEventListener("scroll", hidePop, {passive: true});
window.addEventListener("scroll", hidePop, {passive: true});
window.addEventListener("resize", hidePop);
