// The History view (#172, #239): the evening forecasts so far, then the city's storm-related 311 requests a day
// since 2016 with the neighborhoods in surge, the biggest days of the chosen range, and surge days by neighborhood
// and year. The history is the file the evening run writes from its final labels, which brt-web serves at /history
// (insights.mjs, HISTORY_PATH). It loads the first time the view shows; index.html loads this module before
// views.mjs, so it hears the first "view:change".

import {drawDaily, heatLegend, heatTable} from "./charts.mjs";
import {loadForecast} from "./forecast.mjs";
import {
  HEAT_LEGEND, RANGES, forecastCard, heatmapView, historyFailure, historyMeta, historyUnits, liveDates, loadHistory,
  rangeRows, rangeText, topDays, viewAfterKey,
} from "./insights.mjs";

const SVG = "http://www.w3.org/2000/svg";
const SKELETON_MS = 180; // as on the other views: a quicker answer only dims the page
const SURGE_NOTE = "A neighborhood is in surge on a day when its snow and ice requests, or its tree requests, are at "
  + "least 5 and more than 2 standard deviations above their usual level. The usual level is the average for the "
  + "same weeks in the 3 years before.";
const byId = (id) => document.getElementById(id);
const body = byId("history-body");
// history: the loaded file; range: the switch's choice; frame and top: the parts a new range redraws; width: the
// frame's width at its last drawing.
const state = {started: false, history: null, range: "12m", frame: null, top: null, width: 0};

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

function icon(paths, size = 24) {
  const svg = document.createElementNS(SVG, "svg");
  const attributes = {
    "viewBox": "0 0 24 24", "width": size, "height": size, "fill": "none", "stroke": "currentColor",
    "stroke-width": 2, "stroke-linecap": "round", "stroke-linejoin": "round", "aria-hidden": "true",
  };
  for (const [key, value] of Object.entries(attributes)) svg.setAttribute(key, String(value));
  for (const d of paths) {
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

function emptyBox(title, text) {
  const box = element("div", "", "box brief-empty");
  const mark = element("span", "", "empty-icon");
  mark.append(icon(["M3 3v18h18", "M7 15l4-4 3 3 5-6"]));
  box.append(mark, element("h3", title), element("p", text));
  return box;
}

// The evening forecasts so far, each a card that opens its date on the map.
async function forecastsSoFar() {
  let units;
  try {
    const boundaries = await (await fetch("neighborhoods.geojson")).json();
    units = boundaries.features.map((feature) => feature.properties.unit);
  } catch {
    return [];
  }
  const results = await Promise.all(liveDates().map((date) => loadForecast(date, {units})));
  return results.filter((result) => result.ok).map((result) => forecastCard(result.forecast));
}

function cardsSection(cards) {
  let content = element("p", "No evening forecast to show yet.", "box box-empty");
  if (cards.length > 0) {
    content = element("div", "", "forecast-cards");
    for (const card of cards) {
      const link = element("a", "", card.flagged === "0" ? "box forecast-card" : "box forecast-card has-flags");
      link.href = card.href;
      link.append(element("p", card.title, "eyebrow"), element("p", card.flagged, "forecast-count"),
        element("p", card.unit, "forecast-unit"), element("p", card.top, "forecast-top"));
      content.append(link);
    }
  }
  return section("history-forecasts", "Forecasts so far", "The last 30 evening forecasts since the live run began, "
    + "newest first. Each is graded once its day's labels are final, 48 hours after the day; Model health shows how "
    + "they score over 30 days. Open one to see it on the map.", content);
}

// The chart's key: a line for each line, a bar for the strip.
function chartLegend() {
  const list = element("ul", "", "chart-legend");
  for (const [key, words] of [["requests", "Storm requests"], ["usual", "Usual for the time of year"],
    ["surge", "Neighborhoods in surge"]]) {
    const item = element("li");
    item.append(element("span", "", `key key-${key}`), words);
    list.append(item);
  }
  return list;
}

function topTable(rows, units) {
  const days = topDays(rows, units);
  const box = element("div", "", "box top-box");
  box.append(element("h4", `Biggest days, ${rangeText(rows)}`, "box-title"),
    element("p", "The days with the most neighborhoods in surge; on a tie, more requests first.", "box-sub"));
  if (days.length === 0) {
    box.append(element("p", "No neighborhood was in surge in this range.", "box-note"));
    return box;
  }
  const table = element("table", "", "top-table");
  const headRow = element("tr");
  for (const [text, className] of [["Day", ""], ["In surge", "num-col"], ["Requests", "num-col"],
    ["Times usual", "num-col"]]) {
    const cell = element("th", text, className);
    cell.scope = "col";
    headRow.append(cell);
  }
  const head = element("thead");
  head.append(headRow);
  const list = element("tbody");
  for (const day of days) {
    const line = element("tr");
    line.append(element("td", day.label), element("td", day.surge, "num-col"), element("td", day.requests, "num-col"),
      element("td", day.times, "num-col"));
    list.append(line);
  }
  table.append(head, list);
  const wrap = element("div", "", "top-scroll");
  wrap.append(table);
  box.append(wrap);
  return box;
}

// Draws the chart and the biggest days for the chosen range.
function drawRange() {
  const {history, frame} = state;
  const rows = rangeRows(history, state.range);
  frame.setAttribute("aria-label", `Storm requests a day, ${rangeText(rows)}. The arrow keys move a day; Page Up `
    + "and Page Down move 30 days.");
  state.width = frame.clientWidth;
  drawDaily(frame, {rows, units: historyUnits(history).length, range: state.range});
  const top = topTable(rows, historyUnits(history).length);
  state.top.replaceWith(top);
  state.top = top;
}

function chooseRange(range, focus = false) {
  state.range = range;
  for (const option of byId("history-range").querySelectorAll("[role=radio]")) {
    const on = option.dataset.range === range;
    option.setAttribute("aria-checked", String(on));
    option.tabIndex = on ? 0 : -1;
    if (on && focus) option.focus();
  }
  drawRange();
}

function rangeSwitch() {
  const group = element("div", "", "switch");
  group.id = "history-range";
  group.setAttribute("role", "radiogroup");
  group.setAttribute("aria-label", "Range");
  for (const [range, words] of RANGES) {
    const option = button(words, "switch-option");
    option.setAttribute("role", "radio");
    option.dataset.range = range;
    option.setAttribute("aria-checked", String(range === state.range));
    option.tabIndex = range === state.range ? 0 : -1;
    option.addEventListener("click", () => chooseRange(range));
    group.append(option);
  }
  group.addEventListener("keydown", (event) => {
    const key = {ArrowUp: "ArrowLeft", ArrowDown: "ArrowRight"}[event.key] ?? event.key;
    const next = viewAfterKey(state.range, key, RANGES.map(([range]) => range));
    if (!next) return;
    event.preventDefault();
    chooseRange(next, true);
  });
  return group;
}

function dailySection(history) {
  const tools = element("div", "", "history-tools");
  tools.append(rangeSwitch(), chartLegend());
  const frame = element("div", "", "chart-frame");
  frame.tabIndex = 0;
  frame.setAttribute("role", "group");
  const box = element("div", "", "box chart-box");
  box.append(tools, frame, element("p", SURGE_NOTE, "box-note"));
  state.frame = frame;
  state.top = element("div");
  return section("history-daily", "Storm requests a day", "Snow, ice and tree requests across Boston against the "
    + "usual level for the time of year, and how many of the 24 neighborhoods were in surge.",
  element("p", historyMeta(history), "brief-meta history-meta"), box, state.top);
}

function heatSection(history) {
  const view = heatmapView(history);
  const box = element("div", "", "box heat-box");
  const scroll = element("div", "", "heat-scroll");
  scroll.append(heatTable(view));
  box.append(heatLegend(HEAT_LEGEND), scroll, element("p", view.note, "box-note"));
  return section("history-heat", "Surge days by neighborhood", "How many days each neighborhood was in surge, "
    + "year by year.", box);
}

function renderSkeleton() {
  const box = element("div", "", "box brief-skeleton");
  box.setAttribute("aria-hidden", "true");
  for (const size of ["eyebrow", "line", "line", "short"]) box.append(element("span", "", `skel skel-${size}`));
  body.replaceChildren(box);
}

// Loads once: the forecasts so far and the history together, with a skeleton if they are slow.
async function start() {
  if (state.started) return;
  state.started = true;
  body.setAttribute("aria-busy", "true");
  body.classList.add("is-loading");
  const timer = window.setTimeout(renderSkeleton, SKELETON_MS);
  const [cards, found] = await Promise.all([forecastsSoFar(), loadHistory()]);
  window.clearTimeout(timer);
  const parts = [cardsSection(cards)];
  if (found.ok) {
    state.history = found.history;
    parts.push(dailySection(found.history), heatSection(found.history));
  } else {
    const {title, text} = historyFailure(found.kind, found.detail);
    parts.push(section("history-daily", "Storm requests a day", "Snow, ice and tree requests across Boston.",
      emptyBox(title, text)));
  }
  body.replaceChildren(...parts);
  body.removeAttribute("aria-busy");
  body.classList.remove("is-loading");
  if (found.ok) {
    // On a narrow screen the heatmap scrolls sideways: it opens at the latest years, the names held at the left.
    const scroll = body.querySelector(".heat-scroll");
    scroll.scrollLeft = scroll.scrollWidth;
    drawRange();
    // A new width redraws the chart: the window changed, or the view came back from hidden.
    new ResizeObserver(() => {
      if (state.frame.clientWidth > 0 && state.frame.clientWidth !== state.width) drawRange();
    }).observe(state.frame);
  }
}

document.addEventListener("view:change", (event) => {
  if (event.detail === "history") start();
});
