// The forecast map page (#172): wires the date controls, the map and the ranked list, and draws what forecast.mjs
// loads. Leaflet 1.9.4 comes from index.html, pinned with its integrity hash, as window.L. Every text the page
// prints goes in with textContent. Without Leaflet (a blocked CDN) the list still shows every neighborhood. The
// map's moves follow the reader's prefers-reduced-motion setting, as styles.css does for everything else.

import {
  LEVEL_COLORS, NEUTRAL, addDays, bostonTomorrow, dateLabel, dateShort, failureTitle,
  flaggedLink, forecastLine, heroCount, isDate, issuedText, legend, loadForecast, loadInitial, resultLine,
  thresholdLabel, traceLine,
} from "./forecast.mjs";
import {labelPoint, placeLabels} from "./labels.mjs";

// OpenStreetMap's standard tiles under the neighborhoods, grayed and faded per tile in styles.css. No key:
// OSM's tile policy asks for light use and this credit on the map.
const TILES = "https://tile.openstreetmap.org/{z}/{x}/{y}.png";
const TILE_CREDIT = '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors';
const EDGE = "#ffffff";
const FLAG_EDGE = "#5b0f14";
const MUTED_EDGE = "#64748b"; // the edges while no forecast is shown, so the city's outline stays visible
// Outlines over the colors, copies in a pane of their own that takes no pointer. Hover is a thin ink line; the
// picked neighborhood a thicker ink line on a white halo, so it differs from hover and from a flagged edge.
const OUTLINE = {pane: "emphasis", interactive: false, fill: false, opacity: 1};
const OUTLINES = {
  hover: [{...OUTLINE, color: "#0f172a", weight: 2}],
  selected: [{...OUTLINE, color: "#ffffff", weight: 8}, {...OUTLINE, color: "#0f172a", weight: 3.5}],
};
const DESKTOP = window.matchMedia("(min-width: 900px)");
const STILL = window.matchMedia("(prefers-reduced-motion: reduce)");
const ROWS_ON_A_PHONE = 6; // styles.css shows this many rows on a phone until the list is opened
const SKELETON_MS = 180; // a quicker answer only dims the page, so a refetch never flashes the skeleton
const CARD_TIP = 24; // the card's tip and offset, above the neighborhood's top edge

const view = {
  units: [], rows: new Map(), layers: new Map(), items: new Map(), labels: new Map(), forecast: null, geo: null,
  map: null, bounds: null, outlines: {hover: null, selected: null}, date: null, hovered: null, selected: null,
  request: 0,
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
  if (!layer || !view.map) return;
  const lines = OUTLINES[kind].map((style) => window.L.polygon(layer.getLatLngs(), style));
  view.outlines[kind] = window.L.layerGroup(lines).addTo(view.map);
}

function chip(row) {
  return element("span", row.status, `chip level-${row.level}`);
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

// The card leads with the neighborhood, its recorded status and its chance (cardLead in forecast.mjs); a chance
// printed by rule 2 adds the exact threshold it sits beside.
function card(unit) {
  const row = view.rows.get(unit);
  const head = element("div", "", "card-head");
  head.append(element("p", unit, "card-name"), " ", chip(row));
  const value = element("p", "", "card-value");
  value.append(element("strong", row.text), " chance");
  const box = element("div", "", "card");
  box.append(head, value);
  if (row.note) box.append(element("p", row.note, "card-note"));
  const foot = element("p", thresholdLabel(view.forecast.threshold), "card-foot");
  box.append(bar(row, 0), foot);
  return box;
}

// The list and the map point at each other: a row under the pointer or the keyboard outlines its neighborhood
// and opens its tooltip, and a neighborhood under the pointer highlights its row.
function hover(unit, fromList = false) {
  if (view.hovered && view.hovered !== unit) unhover(view.hovered);
  view.hovered = unit;
  outline("hover", unit);
  const layer = view.layers.get(unit);
  const at = view.labels.get(unit)?.at; // inside the shape, where getCenter() of a bent one may not be
  if (layer && unit === view.selected) layer.closeTooltip(); // the open card already says it all
  else if (layer && fromList) layer.openTooltip(at ? [at.lat, at.lng] : layer.getCenter());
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

// Room around a fit or a fly. Nothing covers the map but its zoom controls, bottom right.
function padding() {
  if (!DESKTOP.matches) return {paddingTopLeft: [16, 16], paddingBottomRight: [16, 16]};
  return {paddingTopLeft: [32, 32], paddingBottomRight: [72, 32]};
}

// above: extra room at the top, for the card standing on a picked neighborhood.
function moveTo(bounds, maxZoom, above = 0) {
  const {paddingTopLeft: [left, top], paddingBottomRight} = padding();
  const options = {paddingTopLeft: [left, top + above], paddingBottomRight, maxZoom};
  if (STILL.matches) view.map.fitBounds(bounds, {...options, animate: false});
  else view.map.flyToBounds(bounds, {...options, duration: 0.9});
}

// Opens a neighborhood's card and flies to it; closing the card, or picking another, lets it go. The card stands
// on the neighborhood's top edge and the move leaves room for it above, so the name, the status and the
// outlined boundary show together, a small neighborhood's too.
function select(unit) {
  const layer = view.layers.get(unit);
  if (!view.map || !layer || !view.rows.has(unit)) return;
  const previous = view.selected;
  view.selected = unit;
  if (previous && previous !== unit) view.items.get(previous)?.classList.remove("is-selected");
  outline("selected", unit);
  view.items.get(unit)?.classList.add("is-selected");
  placeNames();
  layer.closeTooltip();
  const bounds = layer.getBounds();
  const popup = window.L.popup({className: "detail", autoPan: false, maxWidth: 290, offset: [0, -6]})
    .setLatLng([bounds.getNorth(), bounds.getCenter().lng])
    .setContent(card(unit));
  popup.on("remove", () => {
    if (view.selected === unit) clearSelection();
  });
  popup.openOn(view.map);
  moveTo(bounds, 14, (popup.getElement()?.offsetHeight ?? 0) + CARD_TIP);
}

function clearSelection() {
  const unit = view.selected;
  view.selected = null;
  if (!unit) return;
  outline("selected", null);
  view.items.get(unit)?.classList.remove("is-selected");
  placeNames();
}

// What no name may sit under, in the map's pixels: the zoom buttons, the tile credit and the open card.
function covered() {
  const frame = byId("map").getBoundingClientRect();
  const card = document.querySelector("#map .leaflet-popup.detail");
  return [byId("map-controls"), view.map.attributionControl?.getContainer(), card]
    // A closing card fades out at opacity 0 before Leaflet removes it, and covers nothing by then.
    .filter((node) => node && !node.hidden && node.offsetWidth > 0 && node.style.opacity !== "0")
    .map((node) => {
      const box = node.getBoundingClientRect();
      return {left: box.left - frame.left, top: box.top - frame.top, right: box.right - frame.left, bottom: box.bottom - frame.top};
    });
}

// Shows the names that fit at this zoom and place (labels.mjs): the picked neighborhood's first, then the list's
// order, highest chance first, so the top of the list is named first. A name not shown stays laid out
// (visibility), so it can be measured.
function placeNames() {
  const {map} = view;
  if (!map || view.labels.size === 0) return;
  const {x: width, y: height} = map.getSize();
  if (width === 0 || height === 0) return; // not laid out: a phone showing another view
  for (const [unit, label] of view.labels) label.name.classList.toggle("is-picked", unit === view.selected);
  const ranked = view.forecast ? view.forecast.rows.map((row) => row.unit) : [...view.labels.keys()];
  const order = view.selected ? [view.selected, ...ranked.filter((unit) => unit !== view.selected)] : ranked;
  const boxes = order.filter((unit) => view.labels.has(unit)).map((unit) => {
    const {at, name} = view.labels.get(unit);
    const {x, y} = map.latLngToContainerPoint([at.lat, at.lng]);
    return {id: unit, x, y, width: name.offsetWidth, height: name.offsetHeight};
  }).filter((box) => box.width > 0);
  const shown = placeLabels(boxes, {width, height}, covered());
  for (const [unit, label] of view.labels) label.name.classList.toggle("is-shown", shown.has(unit));
}

// Each neighborhood's name, over the colors and the outlines, in a pane of its own that takes no pointer.
function drawNames(boundaries, map) {
  const pane = map.createPane("labels");
  pane.style.zIndex = "460"; // over the outlines (450), under the tooltips (650) and the card (700)
  pane.style.pointerEvents = "none";
  for (const feature of boundaries.features) {
    const {unit} = feature.properties;
    const at = labelPoint(feature.geometry);
    const name = element("span", unit);
    name.setAttribute("aria-hidden", "true"); // the list names every neighborhood for a screen reader
    const icon = window.L.divIcon({className: "hood-label", html: name, iconSize: null});
    window.L.marker([at.lat, at.lng], {icon, pane: "labels", interactive: false, keyboard: false}).addTo(map);
    view.labels.set(unit, {at, name});
  }
  map.on("zoomend moveend resize", placeNames);
}

function drawMap(boundaries) {
  const L = window.L;
  const still = STILL.matches;
  const map = L.map("map", {
    zoomControl: false, zoomSnap: 0.25, minZoom: 10, maxZoom: 15, zoomAnimation: !still, fadeAnimation: !still,
    markerZoomAnimation: !still, inertia: !still,
  });
  const emphasis = map.createPane("emphasis");
  emphasis.style.zIndex = "450"; // over the colors (400), under the tooltips (650) and the card (700)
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
  view.map = map;
  drawNames(boundaries, map);
  view.bounds = view.geo.getBounds();
  map.fitBounds(view.bounds, padding());
  map.setMaxBounds(view.bounds.pad(0.6));
  placeNames(); // the first view's moveend comes before the names are on the map
  byId("zoom-in").addEventListener("click", () => map.zoomIn());
  byId("zoom-out").addEventListener("click", () => map.zoomOut());
  byId("reset-view").addEventListener("click", () => {
    map.closePopup();
    moveTo(view.bounds, 13);
  });
  byId("map-controls").hidden = false;
}

// The panel's top: the date, the result as the big number, one line of names, and when it was issued. The model
// version goes with the run and data ids at the panel's foot.
function renderSummary(forecast) {
  byId("forecast-date").textContent = forecastLine(forecast.date);
  byId("hero-count").textContent = heroCount(forecast);
  byId("result-names").textContent = resultLine(forecast);
  const flagged = byId("view-flagged");
  flagged.textContent = forecast.flagged > 0 ? flaggedLink(forecast) : "";
  flagged.hidden = forecast.flagged === 0;
  byId("issued").textContent = issuedText(forecast);
  byId("summary").classList.toggle("has-flags", forecast.flagged > 0);
  replay(byId("summary"));
  byId("trace").textContent = traceLine(forecast);
}

function swatch(level, color) {
  const mark = element("span", "", level === 2 ? "swatch flagged" : "swatch");
  mark.style.background = color;
  return mark;
}

// The legend: the three levels, flagged first, each with its range of chances.
function renderLegend(threshold) {
  byId("legend").replaceChildren(...legend(threshold).map(({level, color, name, range}, index) => {
    const item = element("li", "", "rise");
    item.style.setProperty("--i", String(index));
    item.append(swatch(level, color), element("span", name, "legend-name"), element("span", range, "legend-range"));
    return item;
  }));
}

// "View all flagged neighborhoods": the ranked list, opened far enough to show every flagged row, takes focus.
function showFlagged() {
  if ((view.forecast?.flagged ?? 0) > ROWS_ON_A_PHONE) setCollapsed(false);
  const title = byId("list-title");
  title.scrollIntoView({block: "start", behavior: STILL.matches ? "auto" : "smooth"});
  title.focus({preventScroll: true});
}

function renderList(forecast) {
  view.items = new Map();
  byId("rows").replaceChildren(...forecast.rows.map((row, index) => {
    const label = element("span", "", "row-name");
    label.append(element("span", row.unit, "name"), " ", row.flagged ? chip(row) : element("span", "Not flagged", "sr-only"));
    const top = element("span", "", "row-top");
    top.append(label, element("span", row.text, "value"));
    const main = element("span", "", "row-main");
    main.append(top, bar(row, index));
    const button = element("button", "", "row-btn");
    button.type = "button";
    button.append(element("span", String(index + 1), "rank"), main);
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

function showDate(date) {
  byId("date").value = date;
  byId("date-text").textContent = dateShort(date);
}

function render(result) {
  view.date = result.date;
  if (isDate(result.date)) showDate(result.date);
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
  }
  byId("notice").hidden = Boolean(forecast);
  if (forecast) {
    renderSummary(forecast);
    renderLegend(forecast.threshold);
    renderList(forecast);
    document.title = `Crestlo · Storm 311 surge forecast, ${dateLabel(forecast.date)}`;
    setStatus(result.notice ?? "");
  } else {
    view.items = new Map();
    byId("rows").replaceChildren();
    document.title = "Crestlo · Storm 311 surge forecast";
    setStatus("");
    showNotice(failureTitle(result.kind), result.message, result.kind);
  }
  byId("tomorrow").disabled = result.date === bostonTomorrow();
  placeNames();
  // The other views draw the same date (home.mjs, brief.mjs): its forecast, or why there is none, and the note when
  // it is today's because tomorrow's is not published yet.
  const detail = {
    date: result.date, forecast, kind: result.kind ?? "", message: result.message ?? "", notice: result.notice ?? "",
  };
  document.dispatchEvent(new CustomEvent("forecast:render", {detail}));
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

// A new date keeps the view the hash names (views.mjs).
function go(date) {
  window.history.pushState(null, "", `?date=${date}${window.location.hash}`);
  run(() => loadForecast(date, {units: view.units}));
}

function latest() {
  window.history.pushState(null, "", `${window.location.pathname}${window.location.hash}`);
  run(() => loadInitial("", {units: view.units}));
}

// The date button opens the browser's own date picker on the hidden input.
function pickDate() {
  const input = byId("date");
  try {
    input.showPicker();
  } catch {
    input.focus();
  }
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
  byId("date-button").addEventListener("click", pickDate);
  byId("notice-latest").addEventListener("click", latest);
  byId("view-flagged").addEventListener("click", showFlagged);
  // The other views ask for a date, or for the latest forecast, with an event (brief.mjs).
  document.addEventListener("forecast:go", (event) => {
    if (isDate(event.detail)) go(event.detail);
  });
  document.addEventListener("forecast:latest", latest);
  // On a phone the map view is not laid out while another view shows, so Leaflet measures it again.
  document.addEventListener("view:change", (event) => {
    if (event.detail === "map") view.map?.invalidateSize();
  });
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
  showDate(isDate(asked) ? asked : bostonTomorrow());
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
