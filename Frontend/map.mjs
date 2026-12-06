// The forecast map page (#172): wires the date controls, the map and the ranked list, and draws what forecast.mjs
// loads. Leaflet 1.9.4 comes from index.html, pinned with its integrity hash, as window.L. Every text the page
// prints goes in with textContent. Without Leaflet (a blocked CDN) the list still shows every neighborhood. The
// map's moves follow the reader's prefers-reduced-motion setting, as styles.css does for everything else.

import {
  LEVEL_COLORS, NEUTRAL, addDays, bostonTomorrow, dateLabel, failureTitle, headline, isDate, issuedText, legend,
  loadForecast, loadInitial, modelText, thresholdLabel, traceLine,
} from "./forecast.mjs";

// OpenStreetMap's standard tiles under the neighborhoods, grayed and faded per tile in styles.css. No key:
// OSM's tile policy asks for light use and this credit on the map.
const TILES = "https://tile.openstreetmap.org/{z}/{x}/{y}.png";
const TILE_CREDIT = '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors';
const EDGE = "#ffffff";
const FLAG_EDGE = "#5b0f14";
const MUTED_EDGE = "#64748b"; // the edges while no forecast is shown, so the city's outline stays visible
// The outline of the neighborhood under the pointer, or picked: a copy in a pane of its own, which takes no pointer.
const OUTLINE = {pane: "emphasis", interactive: false, fill: false, color: "#0f172a", weight: 3, opacity: 1};
const DESKTOP = window.matchMedia("(min-width: 900px)");
const STILL = window.matchMedia("(prefers-reduced-motion: reduce)");
const ROWS_ON_A_PHONE = 6; // styles.css shows this many rows on a phone until the list is opened
const SKELETON_MS = 180; // a quicker answer only dims the page, so a refetch never flashes the skeleton

const view = {
  units: [], rows: new Map(), layers: new Map(), items: new Map(), forecast: null, geo: null, map: null,
  bounds: null, pulses: null, pulse: null, outlines: {hover: null, selected: null}, date: null, hovered: null,
  selected: null, request: 0,
};
const byId = (id) => document.getElementById(id);

function element(tag, text = "", className = "") {
  const node = document.createElement(tag);
  if (text) node.textContent = text;
  if (className) node.className = className;
  return node;
}

// Runs an element's entrance again when it is reused for a new date.
function replay(node) {
  node.classList.remove("rise");
  void node.offsetWidth;
  node.classList.add("rise");
}

function baseStyle(unit) {
  const row = view.rows.get(unit);
  if (!row) return {color: MUTED_EDGE, weight: 1, opacity: 0.9, fillColor: NEUTRAL, fillOpacity: 0.16};
  const flagged = row.level === 2;
  return {
    color: flagged ? FLAG_EDGE : EDGE, weight: flagged ? 2 : 1.2, opacity: 1, fillColor: LEVEL_COLORS[row.level],
    fillOpacity: 0.74,
  };
}

// Flagged outlines over their neighbors' white edges. Only when the colors change: a shape moved in the page
// while the pointer is on it no longer hears the pointer leave, which is why hover and pick use outline().
function raiseFlagged() {
  for (const [unit, layer] of view.layers) {
    if (view.rows.get(unit)?.flagged) layer.bringToFront();
  }
}

function outline(kind, unit) {
  view.outlines[kind]?.remove();
  view.outlines[kind] = null;
  const layer = unit ? view.layers.get(unit) : null;
  if (layer && view.map) view.outlines[kind] = window.L.polygon(layer.getLatLngs(), OUTLINE).addTo(view.map);
}

function chip(row) {
  const mark = element("span", "", `chip level-${row.level}`);
  if (row.flagged) mark.append(element("span", "", "dot pulse"));
  mark.append(row.status);
  return mark;
}

// A row's probability bar: its length is the row's share, and the tick marks the threshold.
function bar(row, index) {
  const track = element("span", "", "bar");
  track.setAttribute("aria-hidden", "true");
  track.style.setProperty("--i", String(index));
  track.style.setProperty("--tick", String(view.forecast.tick));
  const fill = element("span", "", "bar-fill");
  fill.style.setProperty("--share", String(row.share));
  fill.style.background = LEVEL_COLORS[row.level];
  track.append(fill, element("span", "", "bar-tick"));
  return track;
}

function tooltip(unit) {
  const box = element("div");
  const row = view.rows.get(unit);
  if (row) {
    const value = element("p", "", "tip-value");
    value.append(element("strong", row.text), " chance of a surge");
    box.append(value);
  }
  box.append(element("p", row ? `${unit} · ${row.status}` : unit, "tip-unit"));
  return box;
}

function card(unit) {
  const row = view.rows.get(unit);
  const head = element("div", "", "card-head");
  head.append(element("p", unit, "card-name"), chip(row));
  const value = element("p", "", "card-value");
  value.append(element("strong", row.text), "chance of a surge");
  const foot = element("p", `${thresholdLabel(view.forecast.threshold)} · ${dateLabel(view.forecast.date)}`,
    "card-foot");
  const box = element("div", "", "card");
  box.append(head, value, bar(row, 0), foot);
  return box;
}

// The list and the map point at each other: a row under the pointer or the keyboard outlines its neighborhood
// and opens its tooltip, and a neighborhood under the pointer highlights its row.
function hover(unit, fromList = false) {
  if (view.hovered && view.hovered !== unit) unhover(view.hovered);
  view.hovered = unit;
  outline("hover", unit);
  const layer = view.layers.get(unit);
  if (layer && unit === view.selected) layer.closeTooltip(); // the open card already says it all
  else if (layer && fromList) layer.openTooltip(layer.getCenter());
  const item = view.items.get(unit);
  if (!item) return;
  item.classList.add("is-hover");
  if (!fromList && DESKTOP.matches) item.scrollIntoView({block: "nearest", behavior: STILL.matches ? "auto" : "smooth"});
}

function unhover(unit) {
  if (view.hovered === unit) {
    view.hovered = null;
    outline("hover", null);
  }
  view.layers.get(unit)?.closeTooltip();
  view.items.get(unit)?.classList.remove("is-hover");
}

// Room for the floating panels, so a fit or a fly leaves the city or the neighborhood in the open part of the
// map: below the top bar, right of the legend, left of the list and above the credits.
function padding() {
  if (!DESKTOP.matches) return {paddingTopLeft: [16, 16], paddingBottomRight: [16, 16]};
  const frame = byId("map").getBoundingClientRect();
  const box = (selector) => document.querySelector(selector).getBoundingClientRect();
  const shown = (id) => window.getComputedStyle(byId(id)).display !== "none";
  const top = box(".top").bottom - frame.top + 16;
  const left = shown("legend-box") ? box("#legend-box").right - frame.left + 16 : 24;
  const right = shown("list") ? frame.right - box("#list").left + 24 : 24;
  const bottom = frame.bottom - box(".credits").top + 12;
  return {paddingTopLeft: [left, top], paddingBottomRight: [right, bottom]};
}

function moveTo(bounds, maxZoom) {
  const options = {...padding(), maxZoom};
  if (STILL.matches) view.map.fitBounds(bounds, {...options, animate: false});
  else view.map.flyToBounds(bounds, {...options, duration: 0.9});
}

// Flies to a neighborhood and opens its card; closing the card, or picking another, lets it go.
function select(unit) {
  const layer = view.layers.get(unit);
  if (!view.map || !layer || !view.rows.has(unit)) return;
  const previous = view.selected;
  view.selected = unit;
  if (previous && previous !== unit) view.items.get(previous)?.classList.remove("is-selected");
  outline("selected", unit);
  view.items.get(unit)?.classList.add("is-selected");
  layer.closeTooltip();
  moveTo(layer.getBounds(), 14);
  const popup = window.L.popup({className: "detail", autoPan: false, maxWidth: 290, offset: [0, -12]})
    .setLatLng(layer.getCenter())
    .setContent(card(unit));
  popup.on("remove", () => {
    if (view.selected === unit) clearSelection();
  });
  popup.openOn(view.map);
}

function clearSelection() {
  const unit = view.selected;
  view.selected = null;
  if (!unit) return;
  outline("selected", null);
  view.items.get(unit)?.classList.remove("is-selected");
}

function drawMap(boundaries) {
  const L = window.L;
  const still = STILL.matches;
  const map = L.map("map", {
    zoomControl: false, zoomSnap: 0.25, minZoom: 10, maxZoom: 15, zoomAnimation: !still, fadeAnimation: !still,
    markerZoomAnimation: !still, inertia: !still,
  });
  const emphasis = map.createPane("emphasis");
  emphasis.style.zIndex = "450"; // over the colors (400), under the pulse markers (600) and the tooltips (650)
  emphasis.style.pointerEvents = "none";
  L.tileLayer(TILES, {maxZoom: 19, attribution: TILE_CREDIT}).addTo(map);
  view.geo = L.geoJSON(boundaries, {
    style: (feature) => baseStyle(feature.properties.unit),
    onEachFeature(feature, layer) {
      const {unit} = feature.properties;
      view.layers.set(unit, layer);
      layer.bindTooltip(() => tooltip(unit), {sticky: true, direction: "top", offset: [0, -10], className: "tip"});
      layer.on({mouseover: () => hover(unit), mouseout: () => unhover(unit), click: () => select(unit)});
    },
  }).addTo(map);
  view.pulses = L.layerGroup().addTo(map);
  view.pulse = L.divIcon({className: "pulse-marker", iconSize: [12, 12]});
  view.map = map;
  view.bounds = view.geo.getBounds();
  map.fitBounds(view.bounds, padding());
  map.setMaxBounds(view.bounds.pad(0.6));
  byId("zoom-in").addEventListener("click", () => map.zoomIn());
  byId("zoom-out").addEventListener("click", () => map.zoomOut());
  byId("reset-view").addEventListener("click", () => {
    map.closePopup();
    moveTo(view.bounds, 13);
  });
  byId("map-controls").hidden = false;
}

// A pulsing marker on each flagged neighborhood; it takes no pointer, so the neighborhood under it still does.
function renderPulses() {
  if (!view.pulses) return;
  view.pulses.clearLayers();
  for (const [unit, row] of view.rows) {
    const layer = view.layers.get(unit);
    if (row.flagged && layer) {
      window.L.marker(layer.getCenter(), {icon: view.pulse, interactive: false, keyboard: false}).addTo(view.pulses);
    }
  }
}

function renderSummary(forecast) {
  const date = byId("forecast-date");
  date.textContent = dateLabel(forecast.date);
  replay(date);
  const flagged = element("span", "", forecast.flagged ? "pill pill-alert rise" : "pill pill-calm rise");
  flagged.id = "flagged";
  if (forecast.flagged) flagged.append(element("span", "", "dot pulse"));
  flagged.append(headline(forecast));
  const model = element("span", modelText(forecast), "pill pill-outline rise");
  model.id = "model";
  const issued = element("span", issuedText(forecast), "meta-text rise");
  issued.id = "issued";
  [flagged, model, issued].forEach((node, index) => node.style.setProperty("--i", String(index + 1)));
  byId("chips").replaceChildren(flagged, model, issued);
  byId("trace").textContent = traceLine(forecast);
}

function renderLegend(threshold) {
  byId("legend").replaceChildren(...legend(threshold).map(({level, color, name, range}, index) => {
    const swatch = element("span", "", level === 2 ? "swatch flagged" : "swatch");
    swatch.style.background = color;
    const item = element("li", "", "rise");
    item.style.setProperty("--i", String(index));
    item.append(swatch, element("span", name, "legend-name"), " ", element("span", range, "legend-range"));
    return item;
  }));
}

function renderList(forecast) {
  view.items = new Map();
  byId("rows").replaceChildren(...forecast.rows.map((row, index) => {
    const top = element("span", "", "row-top");
    top.append(element("span", row.unit, "name"), element("span", row.text, "value"));
    const main = element("span", "", "row-main");
    main.append(top, bar(row, index));
    const status = element("span", "", "row-status");
    status.append(row.flagged ? chip(row) : element("span", "Not flagged", "sr-only"));
    const button = element("button", "", "row-btn");
    button.type = "button";
    button.append(element("span", String(index + 1), "rank"), main, status);
    button.addEventListener("mouseenter", () => hover(row.unit, true));
    button.addEventListener("mouseleave", () => unhover(row.unit));
    button.addEventListener("focus", () => hover(row.unit, true));
    button.addEventListener("blur", () => unhover(row.unit));
    button.addEventListener("click", () => {
      if (!DESKTOP.matches) byId("map").scrollIntoView({block: "center", behavior: STILL.matches ? "auto" : "smooth"});
      select(row.unit);
    });
    const item = element("li", "", "row rise");
    item.style.setProperty("--i", String(index));
    item.append(button);
    view.items.set(row.unit, item);
    return item;
  }));
  byId("list-toggle").hidden = forecast.rows.length <= ROWS_ON_A_PHONE;
  setCollapsed(true);
}

function setCollapsed(collapsed) {
  byId("list").classList.toggle("is-collapsed", collapsed);
  const toggle = byId("list-toggle");
  toggle.setAttribute("aria-expanded", String(!collapsed));
  toggle.textContent = collapsed ? `Show all ${view.rows.size} neighborhoods` : `Show the first ${ROWS_ON_A_PHONE}`;
}

function setStatus(text) {
  const toast = byId("status");
  toast.textContent = text;
  toast.hidden = !text;
}

// The card in place of the map's colors. Its button goes back to the default view, so it shows only when a
// link or a choice named a date.
function showNotice(title, message, kind) {
  const notice = byId("notice");
  notice.dataset.kind = kind;
  byId("notice-title").textContent = title;
  byId("notice-text").textContent = message;
  byId("notice-latest").hidden = !new URLSearchParams(window.location.search).has("date");
  notice.hidden = false;
}

function render(result) {
  view.date = result.date;
  if (isDate(result.date)) byId("date").value = result.date;
  view.map?.closePopup();
  outline("hover", null);
  const forecast = result.ok ? result.forecast : null;
  view.forecast = forecast;
  view.selected = null;
  view.hovered = null;
  view.rows = new Map((forecast?.rows ?? []).map((row) => [row.unit, row]));
  document.body.classList.remove("is-fetching");
  document.body.dataset.state = forecast ? "ready" : "empty";
  if (view.geo) {
    view.geo.resetStyle();
    raiseFlagged();
    renderPulses();
  }
  byId("notice").hidden = Boolean(forecast);
  if (forecast) {
    renderSummary(forecast);
    renderLegend(forecast.threshold);
    renderList(forecast);
    document.title = `Storm 311 surge forecast, ${dateLabel(forecast.date)}`;
    setStatus(result.notice ?? "");
  } else {
    view.items = new Map();
    byId("rows").replaceChildren();
    document.title = "Storm 311 surge forecast";
    setStatus("");
    showNotice(failureTitle(result.kind), result.message, result.kind);
  }
  byId("tomorrow").disabled = result.date === bostonTomorrow();
}

// A later choice wins: an answer that arrives after the next request started is dropped.
async function run(load) {
  const request = ++view.request;
  document.body.classList.add("is-fetching");
  const timer = window.setTimeout(() => {
    if (request === view.request) document.body.dataset.state = "loading";
  }, SKELETON_MS);
  const result = await load();
  window.clearTimeout(timer);
  if (request !== view.request) return;
  render(result);
}

function go(date) {
  window.history.pushState(null, "", `?date=${date}`);
  run(() => loadForecast(date, {units: view.units}));
}

function latest() {
  window.history.pushState(null, "", window.location.pathname);
  run(() => loadInitial("", {units: view.units}));
}

function current() {
  return isDate(view.date) ? view.date : bostonTomorrow();
}

function wire() {
  byId("date").addEventListener("change", (event) => {
    if (isDate(event.target.value)) go(event.target.value);
  });
  byId("prev").addEventListener("click", () => go(addDays(current(), -1)));
  byId("next").addEventListener("click", () => go(addDays(current(), 1)));
  byId("tomorrow").addEventListener("click", () => go(bostonTomorrow()));
  byId("notice-latest").addEventListener("click", latest);
  byId("list-toggle").addEventListener("click", () => setCollapsed(!byId("list").classList.contains("is-collapsed")));
  window.addEventListener("popstate", () => run(() => loadInitial(window.location.search, {units: view.units})));
}

async function start() {
  let boundaries;
  try {
    const response = await fetch("neighborhoods.geojson");
    if (!response.ok) throw new Error(`status ${response.status}`);
    boundaries = await response.json();
  } catch {
    document.body.dataset.state = "empty";
    showNotice("The map could not load", "The neighborhood boundaries could not be loaded. Reload the page to try again.",
      "network");
    return;
  }
  view.units = boundaries.features.map((feature) => feature.properties.unit);
  const asked = new URLSearchParams(window.location.search).get("date");
  byId("date").value = isDate(asked) ? asked : bostonTomorrow();
  if (window.L) {
    drawMap(boundaries);
  } else {
    const note = byId("map-note");
    note.textContent = "The map could not be loaded. The list has every neighborhood's forecast.";
    note.hidden = false;
  }
  wire();
  await run(() => loadInitial(window.location.search, {units: view.units}));
}

start();
