// The Research view (#172, #239, future work): the "ask the neighbors" experiment of 2026-12-06, a graph
// neural network that reads each neighborhood's neighbors, against today's model, on past data only. Not part of
// the forecast. The answer in four numbers, a map of where the network did better with the links it reads, every
// version on 2024 and on the test days, how the network works, and what it means. The rules are in insights.mjs,
// and every text goes in with textContent. It loads the first time the view shows; index.html loads this module
// before views.mjs, so it hears the first "view:change".

import {labelPoint, placeLabels} from "./labels.mjs";
import {
  RESEARCH_COMPARES, RESEARCH_FAMILIES, RESEARCH_LINKS, loadResearch, researchBaselineNote, researchCard,
  researchDots, researchFailure, researchLegend, researchMeta, researchRows, researchSplit, researchTakeaways,
  researchTiles, researchUnits, researchVerdict, researchVersionRows, viewAfterKey,
} from "./insights.mjs";

const SVG = "http://www.w3.org/2000/svg";
// OpenStreetMap's standard tiles, grayed and faded per tile in styles.css, as on the Map view.
const TILES = "https://tile.openstreetmap.org/{z}/{x}/{y}.png";
const TILE_CREDIT = '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors';
// The map's classes, from a clear gain (2) to a clear loss (-2): blue for better and red for worse around a gray
// middle, checked with the dataviz palette validator (each arm light to dark, the pairs apart for color-blind
// readers). No text relies on them: the legend, the hover and the table say each class in words.
const CLASS_COLORS = new Map([[2, "#1b64be"], [1, "#6aabf1"], [0, "#efefef"], [-1, "#e98780"], [-2, "#af3535"]]);
const NOT_SCORED = {fillColor: "#ffffff", fillOpacity: 0.85, color: "#8e8e93", weight: 1, opacity: 1, dashArray: "3 3"};
const INK = "#1d1d1f";
// A border link is a solid line, a look-alike link a dotted one, on the map and in its key.
const DASHES = {border: null, alike: "1 6"};
const NAME_DROP = 7; // a name sits under its neighborhood's dot, this many pixels down
// The hover card opens away from the map's nearest edge, which would cut it: down in the top half, up in the
// bottom half, and sideways within this many pixels of the left or right edge.
const TIP_ROOM = 140;
const TIP_OFFSETS = {top: [0, -12], bottom: [0, 12], left: [-12, 0], right: [12, 0]};
const COMPARES = Object.keys(RESEARCH_COMPARES);
const STEPS = [
  ["Read each neighborhood", "A small network turns each neighborhood's inputs for the day into a summary: the "
    + "same 31 today's model reads, and the usual chance of a surge for that date, the seasonal baseline's."],
  ["Ask the neighbors", "Twice over, each neighborhood adds the average summary of its border neighbors and of "
    + "its look-alikes, each kind with weights of its own."],
  ["Forecast", "A last layer turns each neighborhood's summary into its chance of a surge."],
];
// The chart of every version, in CSS pixels: a row a version, a gap between families, the panel's title above
// and its axis below. On a narrow screen the panels stack and each name sits over its row.
const CHART = {row: 28, rowStacked: 44, familyGap: 12, head: 30, axis: 26, label: 230, gap: 40, right: 16, dot: 6,
  stack: 640, tickGap: 40};
const MOVES = {ArrowDown: 1, ArrowUp: -1};
const SKELETON_MS = 180; // as on the other views: a quicker answer only dims the page
const STILL = window.matchMedia("(prefers-reduced-motion: reduce)");
const byId = (id) => document.getElementById(id);
const body = byId("research-body");
// doc: the loaded file; compare: the switch's choice; shown: the kinds of link on the map; units: each
// neighborhood's row in the comparison; map, geo, layers, points, labels, links and focus: the map's parts; side,
// table and legend: the parts a new comparison redraws; chart, tip, live, row and width: the chart's.
const state = {
  started: false, doc: null, compare: "model", shown: {border: true, alike: false}, units: new Map(),
  map: null, geo: null, bounds: null, layers: new Map(), points: new Map(), labels: new Map(), links: {}, focus: null,
  hovered: null, side: null, table: null, chart: null, tip: null, live: null, row: -1, width: 0, dots: null,
  panels: null,
};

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

function shape(tag, attributes = {}, text = "") {
  const node = document.createElementNS(SVG, tag);
  for (const [key, value] of Object.entries(attributes)) node.setAttribute(key, String(value));
  if (text) node.textContent = text;
  return node;
}

function icon(paths, size = 18) {
  const svg = shape("svg", {
    "viewBox": "0 0 24 24", "width": size, "height": size, "fill": "none", "stroke": "currentColor",
    "stroke-width": 2, "stroke-linecap": "round", "stroke-linejoin": "round", "aria-hidden": "true",
  });
  for (const d of paths) svg.append(shape("path", {d}));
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
  mark.append(icon(["M9 3h6M10 3v6l-5 9a2 2 0 0 0 2 3h10a2 2 0 0 0 2-3l-5-9V3"], 24));
  box.append(mark, element("h3", title), element("p", text));
  return box;
}

// A class's swatch: its color, or a dashed white box for a neighborhood not scored.
function swatch(cls) {
  const mark = element("span", "", cls === null ? "swatch swatch-none" : "swatch");
  if (cls !== null) mark.style.background = CLASS_COLORS.get(cls);
  return mark;
}

// A kind of link's key: a short line drawn as the map draws it.
function linkKey(kind) {
  const svg = shape("svg", {viewBox: "0 0 26 8", width: 26, height: 8, class: "link-key", "aria-hidden": "true"});
  const line = shape("line", {x1: 2, y1: 4, x2: 24, y2: 4, stroke: INK, "stroke-width": 2, "stroke-linecap": "round"});
  if (DASHES[kind]) line.setAttribute("stroke-dasharray", DASHES[kind]);
  svg.append(line);
  return svg;
}

// The answer at the top: one line, then the four numbers.
function answerBox(doc) {
  const box = element("div", "", "box research-answer");
  const tiles = element("div", "", "tiles tiles-4");
  for (const tile of researchTiles(doc)) {
    const node = element("div", "", "tile");
    node.append(element("p", tile.title, "tile-title"), element("p", tile.value, "tile-value"),
      element("p", tile.detail, "tile-detail"));
    tiles.append(node);
  }
  box.append(element("p", researchVerdict(doc), "research-verdict"), tiles,
    element("p", "PR-AUC, from 0 to 1, scores how well a model's chances put surge days ahead of quiet days; "
      + `higher is better. A neighborhood counts once it had ${doc.min_test_surges} surge days on the test days.`,
    "box-note"));
  return box;
}

// The map's fill for a neighborhood in the chosen comparison.
function fill(unit) {
  const row = state.units.get(unit);
  if (!row || row.cls === null) return NOT_SCORED;
  return {fillColor: CLASS_COLORS.get(row.cls), fillOpacity: 0.86, color: "#ffffff", weight: 1.2, opacity: 1,
    dashArray: null};
}

const point = (unit) => {
  const at = state.points.get(unit);
  return [at.lat, at.lng];
};

function tip(unit) {
  const card = researchCard(state.doc, unit, state.compare);
  const box = element("div", "", "research-tip");
  box.append(element("p", unit, "research-tip-name"));
  const words = element("p", "", "research-tip-words");
  words.append(swatch(card.cls), element("span", card.words));
  box.append(words);
  for (const [name, value] of card.scores) {
    const line = element("p", "", name === "Difference" ? "research-tip-line is-diff" : "research-tip-line");
    line.append(element("span", name), element("strong", value));
    box.append(line);
  }
  const list = (names) => (names.length > 0 ? names.join(", ") : "none");
  box.append(element("p", card.surges, "research-tip-more"),
    element("p", `Border: ${list(card.border)}`, "research-tip-more"),
    element("p", `Look-alike: ${list(card.alike)}`, "research-tip-more"));
  return box;
}

// A neighborhood under the pointer: its outline, and a line to every neighbor it asks, both kinds.
function focus(unit) {
  state.focus?.remove();
  state.focus = null;
  state.hovered = unit;
  const L = window.L;
  const layer = unit ? state.layers.get(unit) : null;
  if (!layer || !state.map) {
    placeNames();
    return;
  }
  const parts = [L.polygon(layer.getLatLngs(), {pane: "research-focus", interactive: false, fill: false, color: INK,
    weight: 2.5})];
  const card = researchCard(state.doc, unit, state.compare);
  for (const kind of Object.keys(RESEARCH_LINKS)) {
    for (const other of card[kind]) {
      parts.push(L.polyline([point(unit), point(other)], {pane: "research-focus", interactive: false, color: INK,
        weight: 3, opacity: 1, dashArray: DASHES[kind] ? "1 7" : null, lineCap: "round"}));
    }
  }
  state.focus = L.layerGroup(parts).addTo(state.map);
  placeNames();
}

// What no name may sit under: the zoom buttons and the tile credit.
function covered() {
  const frame = byId("research-map").getBoundingClientRect();
  return [byId("research-controls"), state.map.attributionControl?.getContainer()]
    .filter((node) => node && node.offsetWidth > 0)
    .map((node) => {
      const box = node.getBoundingClientRect();
      return {left: box.left - frame.left, top: box.top - frame.top, right: box.right - frame.left,
        bottom: box.bottom - frame.top};
    });
}

// The names that fit (labels.mjs): the neighborhood under the pointer first, then the largest differences.
function placeNames() {
  const {map} = state;
  if (!map || state.labels.size === 0) return;
  const {x: width, y: height} = map.getSize();
  if (width === 0 || height === 0) return;
  const weight = (row) => (row.diff === null ? -1 : Math.abs(row.diff));
  const ranked = [...state.units.values()].sort((a, b) => weight(b) - weight(a)).map((row) => row.unit);
  const order = state.hovered ? [state.hovered, ...ranked.filter((unit) => unit !== state.hovered)] : ranked;
  const boxes = order.filter((unit) => state.labels.has(unit)).map((unit) => {
    const {at, name} = state.labels.get(unit);
    const {x, y} = map.latLngToContainerPoint([at.lat, at.lng]);
    return {id: unit, x, y: y + NAME_DROP + name.offsetHeight / 2, width: name.offsetWidth, height: name.offsetHeight};
  }).filter((box) => box.width > 0);
  const shown = placeLabels(boxes, {width, height}, covered());
  for (const [unit, label] of state.labels) {
    label.name.classList.toggle("is-shown", shown.has(unit));
    label.name.classList.toggle("is-picked", unit === state.hovered);
  }
}

function drawLinks(kind) {
  const L = window.L;
  const group = L.layerGroup(state.doc.graph[kind].map(([a, b]) => L.polyline([point(a), point(b)], {
    pane: "research-links", interactive: false, color: INK, weight: 1.6, opacity: 0.6, dashArray: DASHES[kind],
    lineCap: "round",
  })));
  state.links[kind] = group;
  if (state.shown[kind]) group.addTo(state.map);
}

function drawMap(boundaries) {
  const L = window.L;
  const still = STILL.matches;
  const map = L.map("research-map", {
    zoomControl: false, zoomSnap: 0.25, minZoom: 10, maxZoom: 15, scrollWheelZoom: false, zoomAnimation: !still,
    fadeAnimation: !still, markerZoomAnimation: !still, inertia: !still,
  });
  state.map = map;
  for (const [name, zIndex] of [["research-links", 440], ["research-focus", 445], ["research-nodes", 450],
    ["research-labels", 460]]) {
    const pane = map.createPane(name);
    pane.style.zIndex = String(zIndex); // over the colors (400), under the tooltips (650)
    pane.style.pointerEvents = "none";
  }
  L.tileLayer(TILES, {maxZoom: 19, attribution: TILE_CREDIT}).addTo(map);
  state.geo = L.geoJSON(boundaries, {
    style: (feature) => fill(feature.properties.unit),
    onEachFeature(feature, layer) {
      const {unit} = feature.properties;
      state.layers.set(unit, layer);
      state.points.set(unit, labelPoint(feature.geometry));
      // Before the tooltip's own handlers, so the card opens on the right side from its first frame.
      const aim = (event) => {
        const card = layer.getTooltip();
        if (!card) return;
        const {x, y} = map.mouseEventToContainerPoint(event.originalEvent);
        const {x: width, y: height} = map.getSize();
        const side = x < TIP_ROOM ? "right" : x > width - TIP_ROOM ? "left" : "";
        const direction = side || (y < height / 2 ? "bottom" : "top");
        card.options.direction = direction;
        card.options.offset = TIP_OFFSETS[direction];
      };
      layer.on({mouseover: (event) => {
        aim(event);
        focus(unit);
      }, mousemove: aim, mouseout: () => focus(null)});
      layer.bindTooltip(() => tip(unit), {sticky: true, direction: "top", offset: TIP_OFFSETS.top, className: "tip"});
    },
  }).addTo(map);
  for (const kind of Object.keys(RESEARCH_LINKS)) drawLinks(kind);
  for (const [unit, at] of state.points) {
    L.circleMarker([at.lat, at.lng], {pane: "research-nodes", interactive: false, radius: 3.5, color: INK,
      weight: 1.5, fillColor: "#ffffff", fillOpacity: 1}).addTo(map);
    const name = element("span", unit);
    name.setAttribute("aria-hidden", "true"); // the table names every neighborhood for a screen reader
    const label = L.divIcon({className: "hood-label research-label", html: name, iconSize: null});
    L.marker([at.lat, at.lng], {icon: label, pane: "research-labels", interactive: false, keyboard: false}).addTo(map);
    state.labels.set(unit, {at, name});
  }
  state.bounds = state.geo.getBounds();
  map.fitBounds(state.bounds, {padding: [16, 16]});
  map.setMaxBounds(state.bounds.pad(0.6));
  map.on("zoomend moveend resize", placeNames);
  placeNames();
  byId("research-zoom-in").addEventListener("click", () => map.zoomIn());
  byId("research-zoom-out").addEventListener("click", () => map.zoomOut());
  byId("research-reset").addEventListener("click", () => map.fitBounds(state.bounds, {padding: [16, 16]}));
  byId("research-controls").hidden = false;
}

function zoomControls() {
  const controls = element("div", "", "map-controls research-controls");
  controls.id = "research-controls";
  controls.setAttribute("role", "group");
  controls.setAttribute("aria-label", "Map view");
  controls.hidden = true;
  for (const [id, label, paths] of [["research-zoom-in", "Zoom in", ["M12 5v14M5 12h14"]],
    ["research-zoom-out", "Zoom out", ["M5 12h14"]],
    ["research-reset", "Show all of Boston", ["M4 9V4h5M20 9V4h-5M4 15v5h5M20 15v5h-5"]]]) {
    const control = button("", "icon-btn");
    control.id = id;
    control.setAttribute("aria-label", label);
    control.append(icon(paths));
    controls.append(control);
  }
  return controls;
}

// The panel beside the map: the comparison as one number, and its legend with how many neighborhoods each class
// holds.
function renderSide() {
  const {doc, compare} = state;
  const split = researchSplit(doc, compare);
  const count = element("div", "", "research-count");
  count.append(element("p", split.title, "eyebrow"), element("p", split.value, "research-count-value"),
    element("p", split.detail, "research-count-detail"));
  if (split.median) count.append(element("p", split.median, "research-count-median"));
  const legend = element("ul", "", "research-legend");
  legend.setAttribute("aria-label", "Difference in PR-AUC on the test days");
  for (const item of researchLegend(doc, compare)) {
    const row = element("li", "", item.count === 0 ? "is-empty" : "");
    row.append(swatch(item.cls), element("span", item.label, "research-legend-name"),
      element("span", String(item.count), "research-legend-count"));
    legend.append(row);
  }
  state.side.replaceChildren(count, legend);
}

function linksBox(doc) {
  const box = element("div", "", "research-links");
  box.append(element("p", "Links the network reads", "eyebrow"));
  for (const [kind, words] of Object.entries(RESEARCH_LINKS)) {
    const toggle = button("", "link-toggle");
    toggle.setAttribute("aria-pressed", String(state.shown[kind]));
    toggle.append(element("span", "", "link-check"), linkKey(kind), element("span", words.name, "link-name"),
      element("span", String(doc.graph[kind].length), "link-count"));
    toggle.addEventListener("click", () => {
      state.shown[kind] = !state.shown[kind];
      toggle.setAttribute("aria-pressed", String(state.shown[kind]));
      const group = state.links[kind];
      if (!group || !state.map) return;
      if (state.shown[kind]) group.addTo(state.map);
      else group.remove();
    });
    box.append(toggle, element("p", words.about, "link-about"));
  }
  box.append(element("p", "Hover a neighborhood to see every neighbor it asks.", "link-about link-hint"));
  return box;
}

// The table under the map: every neighborhood in the chosen comparison, the largest gain first.
function renderTable() {
  const {doc, compare} = state;
  const {mine, other} = RESEARCH_COMPARES[compare];
  const names = [doc[mine], doc[other]].map((id) => doc.versions.find((version) => version.id === id).name);
  const table = element("table", "", "top-table research-rows");
  const headRow = element("tr");
  for (const [text, className] of [["Neighborhood", ""], ["Surge days", "num-col"], [names[0], "num-col"],
    [names[1], "num-col"], ["Difference", "num-col"]]) {
    const cell = element("th", text, className);
    cell.scope = "col";
    headRow.append(cell);
  }
  const head = element("thead");
  head.append(headRow);
  const list = element("tbody");
  for (const row of researchRows(doc, compare)) {
    const line = element("tr");
    const unit = element("td", "", "research-unit");
    unit.append(swatch(row.cls), element("span", row.unit));
    line.append(unit, element("td", row.surges, "num-col"), element("td", row.mine, "num-col"),
      element("td", row.other, "num-col"), element("td", row.diff, "num-col research-diff"));
    list.append(line);
  }
  table.append(head, list);
  const wrap = element("div", "", "top-scroll");
  wrap.append(table);
  state.table.replaceChildren(element("summary", "Table view: every neighborhood"), wrap);
}

function chooseCompare(compare, focusIt = false) {
  state.compare = compare;
  for (const option of byId("research-compare").querySelectorAll("[role=radio]")) {
    const on = option.dataset.compare === compare;
    option.setAttribute("aria-checked", String(on));
    option.tabIndex = on ? 0 : -1;
    if (on && focusIt) option.focus();
  }
  state.units = new Map(researchUnits(state.doc, compare).map((row) => [row.unit, row]));
  state.geo?.setStyle((feature) => fill(feature.properties.unit));
  if (state.hovered) {
    state.layers.get(state.hovered)?.closeTooltip();
    focus(null);
  }
  renderSide();
  renderTable();
  placeNames();
}

function compareSwitch() {
  const group = element("div", "", "switch");
  group.id = "research-compare";
  group.setAttribute("role", "radiogroup");
  group.setAttribute("aria-label", "Compare");
  for (const compare of COMPARES) {
    const option = button(RESEARCH_COMPARES[compare].label, "switch-option");
    option.setAttribute("role", "radio");
    option.dataset.compare = compare;
    option.setAttribute("aria-checked", String(compare === state.compare));
    option.tabIndex = compare === state.compare ? 0 : -1;
    option.addEventListener("click", () => chooseCompare(compare));
    group.append(option);
  }
  group.addEventListener("keydown", (event) => {
    const key = {ArrowUp: "ArrowLeft", ArrowDown: "ArrowRight"}[event.key] ?? event.key;
    const next = viewAfterKey(state.compare, key, COMPARES);
    if (!next) return;
    event.preventDefault();
    chooseCompare(next, true);
  });
  return group;
}

function mapSection(doc) {
  const frame = element("div", "", "research-map-frame");
  const map = element("div");
  map.id = "research-map";
  map.setAttribute("role", "region");
  map.setAttribute("aria-label", "Map of Boston neighborhoods colored by the difference in PR-AUC on the test days");
  frame.append(map, zoomControls());
  if (!window.L) frame.append(element("p", "The map could not load. The table below has every neighborhood.", "map-note"));
  state.side = element("div", "", "research-count-box");
  const side = element("div", "", "research-side");
  side.append(state.side, linksBox(doc));
  const grid = element("div", "", "research-map-grid");
  grid.append(frame, side);
  state.table = element("details", "", "members research-table");
  const tools = element("div", "", "history-tools");
  tools.append(compareSwitch());
  const box = element("div", "", "box research-map-box");
  box.append(tools, grid, state.table);
  return section("research-where", "Where the network did better", "Each neighborhood's difference in PR-AUC on the "
    + "test days, and the links between neighborhoods the network reads.", box);
}

// The chart of every version: two panels of one width of PR-AUC, 2024's and the test days', a dot a version and
// a dashed line at today's model. One hover card serves both, by pointer or by the up and down arrow keys.
function drawVersions() {
  const frame = state.chart;
  const view = state.dots;
  const width = Math.max(300, Math.floor(frame.clientWidth));
  state.width = width;
  const stacked = width < CHART.stack;
  const rowH = stacked ? CHART.rowStacked : CHART.row;
  const labelW = stacked ? 0 : CHART.label;
  const middles = [];
  let at = 0;
  view.rows.forEach((row, index) => {
    if (index > 0 && row.family !== view.rows[index - 1].family) at += CHART.familyGap;
    middles.push(at + (stacked ? rowH - 12 : rowH / 2));
    at += rowH;
  });
  const plotH = at;
  const panelH = CHART.head + plotH + CHART.axis;
  const plotW = stacked ? width - CHART.right : (width - labelW - CHART.gap - CHART.right) / 2;
  const panels = view.panels.map((panel, index) => {
    const left = stacked ? 0 : labelW + index * (plotW + CHART.gap);
    const top = stacked ? index * (panelH + 18) : 0;
    const x = (value) => left + CHART.dot + ((value - panel.low) / (panel.high - panel.low)) * (plotW - 2 * CHART.dot);
    return {...panel, left, top, x};
  });
  const height = stacked ? panelH * 2 + 18 : panelH;
  const chart = shape("svg", {viewBox: `0 0 ${width} ${height}`, width, height, class: "versions", "aria-hidden": "true"});
  const hits = shape("g");
  for (const panel of panels) {
    const plotTop = panel.top + CHART.head;
    const group = shape("g");
    group.append(shape("text", {x: panel.left, y: panel.top + 15, class: "panel-title"}, panel.title));
    let last = -Infinity;
    for (const tick of panel.ticks) {
      const x = panel.x(tick);
      group.append(shape("line", {x1: x, x2: x, y1: plotTop - 4, y2: plotTop + plotH, class: "gridline"}));
      if (x - last < CHART.tickGap) continue;
      last = x;
      group.append(shape("text", {x, y: plotTop + plotH + 17, class: "tick tick-x"}, tick.toFixed(2)));
    }
    const ref = panel.x(panel.reference);
    group.append(shape("line", {x1: ref, x2: ref, y1: plotTop - 4, y2: plotTop + plotH, class: "reference-line"}));
    view.rows.forEach((row, index) => {
      const y = plotTop + middles[index];
      if (stacked || panel.key === panels[0].key) {
        const label = stacked
          ? shape("text", {x: 0, y: y - 15, class: `version-name is-${row.family}`}, row.name)
          : shape("text", {x: labelW - 16, y, class: `version-name is-${row.family}`, "text-anchor": "end"}, row.name);
        group.append(label);
      }
      group.append(shape("line", {x1: panel.left, x2: panel.left + plotW, y1: y, y2: y, class: "row-rule"}));
      group.append(shape("circle", {cx: panel.x(row[panel.key]), cy: y, r: CHART.dot,
        class: `vdot vdot-${row.family}`, "data-row": index}));
      // The hit area is the whole row, across both panels side by side, so a reader aims at a version, not a dot.
      if (!stacked && panel.key !== panels[0].key) return;
      const hit = shape("rect", {x: 0, y: y - (stacked ? rowH - 12 : rowH / 2), width, height: rowH, class: "hit"});
      hit.addEventListener("pointerenter", () => setRow(index));
      hits.append(hit);
    });
    chart.append(group);
  }
  chart.append(hits);
  chart.addEventListener("pointerleave", () => setRow(-1));
  state.panels = {panels, middles, stacked};
  frame.querySelector("svg")?.remove();
  frame.prepend(chart);
  if (state.row >= 0) setRow(state.row);
}

// Lights one version's dots and shows its card beside its test-days dot; -1 hides it.
function setRow(index) {
  state.row = index;
  const frame = state.chart;
  for (const dot of frame.querySelectorAll(".vdot")) dot.classList.toggle("is-on", Number(dot.dataset.row) === index);
  frame.classList.toggle("has-row", index >= 0);
  if (index < 0) {
    state.tip.hidden = true;
    return;
  }
  const row = state.dots.rows[index];
  state.tip.replaceChildren(element("p", row.name, "tip-date"), ...row.tip.map((line) => element("p", line, "tip-line")));
  state.tip.hidden = false;
  const {panels, middles, stacked} = state.panels;
  const last = panels.at(-1);
  const y = last.top + CHART.head + middles[index];
  const x = last.x(row[last.key]);
  const tipW = state.tip.offsetWidth;
  // Beside the dot, on its right, or on its left where the right has no room: never over the dot it describes.
  let left = x + 16;
  if (stacked) left = Math.min(state.width - tipW, x - tipW / 2);
  else if (left + tipW > state.width) left = x - 16 - tipW;
  const top = stacked ? y + 14 : Math.max(0, y - state.tip.offsetHeight / 2);
  state.tip.style.left = `${Math.max(0, left)}px`;
  state.tip.style.top = `${top}px`;
}

function versionsSection(doc) {
  const legend = element("ul", "", "chart-legend");
  for (const [family, words] of RESEARCH_FAMILIES) {
    const item = element("li");
    item.append(element("span", "", `key key-dot key-${family}`), words);
    legend.append(item);
  }
  const reference = element("li");
  reference.append(element("span", "", "key key-reference"), "Today's model's score");
  legend.append(reference);
  const frame = element("div", "", "chart-frame versions-frame");
  frame.tabIndex = 0;
  frame.setAttribute("role", "group");
  frame.setAttribute("aria-label", "PR-AUC of every version on 2024 and on the test days. The up and down arrow keys "
    + "move a version; the table view below lists them all.");
  state.tip = element("div", "", "chart-tip");
  state.tip.hidden = true;
  state.live = element("p", "", "sr-only");
  state.live.setAttribute("aria-live", "polite");
  frame.append(state.tip, state.live);
  frame.addEventListener("keydown", (event) => {
    const rows = state.dots.rows.length;
    let next = null;
    if (event.key in MOVES) next = state.row < 0 ? 0 : Math.max(0, Math.min(rows - 1, state.row + MOVES[event.key]));
    if (event.key === "Home") next = 0;
    if (event.key === "End") next = rows - 1;
    if (event.key === "Escape") next = -1;
    if (next === null) return;
    event.preventDefault();
    setRow(next);
    if (next >= 0) state.live.textContent = `${state.dots.rows[next].name}. ${state.dots.rows[next].tip.join(". ")}.`;
  });
  frame.addEventListener("blur", () => setRow(-1));
  state.chart = frame;
  const details = element("details", "", "members");
  details.append(element("summary", "Table view: every version"));
  const table = element("table", "", "top-table");
  const headRow = element("tr");
  for (const [text, className] of [["Version", ""], [`PR-AUC ${doc.periods.pick}`, "num-col"],
    ["PR-AUC test", "num-col"], [`F1 ${doc.periods.pick}`, "num-col"], ["F1 test", "num-col"],
    ["Fairness gap", "num-col"]]) {
    const cell = element("th", text, className);
    cell.scope = "col";
    headRow.append(cell);
  }
  const head = element("thead");
  head.append(headRow);
  const list = element("tbody");
  for (const row of researchVersionRows(doc)) {
    const line = element("tr");
    line.append(element("td", row.name), ...row.cells.map((cell) => element("td", cell, "num-col")));
    list.append(line);
  }
  table.append(head, list);
  const wrap = element("div", "", "top-scroll");
  wrap.append(table);
  details.append(wrap, element("p", `The fairness gap is the difference in surges caught between higher- and `
    + `lower-poverty neighborhoods on ${doc.periods.pick}; the project's limit is 0.15.`, "box-note"));
  const box = element("div", "", "box chart-box");
  box.append(legend, frame, element("p", researchBaselineNote(doc), "box-note"), details);
  return section("research-versions", "Every version, on 2024 and on the test days", "Each dot is one version's "
    + "PR-AUC over all neighborhoods. 2024 picks the model and the test days score it once. Compare the versions "
    + "within a period: each period has storms of its own.", box);
}

function howSection() {
  const list = element("ol", "", "loop loop-3");
  STEPS.forEach(([title, text], index) => {
    const step = element("li", "", "loop-step");
    step.append(element("span", String(index + 1), "loop-number"), element("p", title, "loop-title"),
      element("p", text, "loop-text"));
    list.append(step);
  });
  const box = element("div", "", "box loop-box");
  box.append(list, element("p", "Today's model, LightGBM, reads each neighborhood on its own. The LightGBM "
    + "versions here add the neighbors' recent requests as inputs instead. The network was built in PyTorch for "
    + "this experiment and is not in the project's stack.", "box-note"));
  return section("research-how", "How the network works", "A graph neural network: each neighborhood asks its "
    + "neighbors before it forecasts.", box);
}

function meaningSection(doc) {
  const box = element("div", "", "box");
  const list = element("ul", "", "how-list research-takeaways");
  list.append(...researchTakeaways(doc).map((line) => element("li", line)));
  box.append(list);
  return section("research-meaning", "What it means", "In plain words, from the numbers above.", box,
    element("p", researchMeta(doc), "brief-meta research-meta"));
}

function renderSkeleton() {
  const box = element("div", "", "box brief-skeleton");
  box.setAttribute("aria-hidden", "true");
  for (const size of ["eyebrow", "line", "line", "short"]) box.append(element("span", "", `skel skel-${size}`));
  body.replaceChildren(box);
}

// Loads once: the results and the boundaries together, with a skeleton if they are slow.
async function start() {
  if (state.started) {
    state.map?.invalidateSize();
    return;
  }
  state.started = true;
  body.setAttribute("aria-busy", "true");
  body.classList.add("is-loading");
  const timer = window.setTimeout(renderSkeleton, SKELETON_MS);
  const [found, boundaries] = await Promise.all([loadResearch(), fetch("neighborhoods.geojson")
    .then((response) => (response.ok ? response.json() : null)).catch(() => null)]);
  window.clearTimeout(timer);
  body.removeAttribute("aria-busy");
  body.classList.remove("is-loading");
  if (!found.ok) {
    const {title, text} = researchFailure(found.kind, found.detail);
    body.replaceChildren(emptyBox(title, text));
    return;
  }
  const doc = found.research;
  state.doc = doc;
  state.dots = researchDots(doc);
  state.units = new Map(researchUnits(doc, state.compare).map((row) => [row.unit, row]));
  const top = element("div", "", "health-top");
  top.append(element("span", "Future work · past data only · not part of the forecast", "example-tag"));
  body.replaceChildren(top, section("research-answer", "The answer", "Does knowing the neighbors help the forecast? "
    + "Tested on past days, the same way today's model was chosen.", answerBox(doc)),
  mapSection(doc), versionsSection(doc), howSection(), meaningSection(doc));
  renderSide();
  renderTable();
  if (window.L && boundaries) drawMap(boundaries);
  drawVersions();
  // A new width redraws the chart and resizes the map: the window changed, or the view came back from hidden.
  new ResizeObserver(() => {
    if (state.chart.clientWidth > 0 && state.chart.clientWidth !== state.width) drawVersions();
  }).observe(state.chart);
  new ResizeObserver(() => state.map?.invalidateSize()).observe(byId("research-map"));
}

document.addEventListener("view:change", (event) => {
  if (event.detail === "research") start();
});
