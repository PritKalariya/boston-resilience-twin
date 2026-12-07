// The files the map page ships (#172, #239): the boundaries are the contract's 24 neighborhoods, the one
// library is pinned with integrity hashes, the attribution and the advisory note are on the page, every local file
// it loads exists, the logo files stay small, and no script writes HTML.

import assert from "node:assert/strict";
import {existsSync, readFileSync, statSync} from "node:fs";
import {test} from "node:test";

import {LEVEL_COLORS, forecastPath} from "../forecast.mjs";
import {HISTORY_PATH, briefPath} from "../insights.mjs";

const REPO = new URL("../../", import.meta.url);
const FRONTEND = new URL("Frontend/", REPO);
const read = (path, base = FRONTEND) => readFileSync(new URL(path, base), "utf8");
const UNITS = JSON.parse(read("docs/contracts/schemas/forecast-row.schema.json", REPO)).$defs.unit.enum;
const HTML = read("index.html");
const BOUNDARIES = JSON.parse(read("neighborhoods.geojson"));
const BOSTON = {west: -71.3, east: -70.8, south: 42.2, north: 42.45};

function rings(geometry) {
  return geometry.type === "Polygon" ? geometry.coordinates : geometry.coordinates.flat();
}

test("the boundaries are the contract's 24 neighborhoods, one feature each, in name order", () => {
  assert.equal(BOUNDARIES.type, "FeatureCollection");
  assert.deepEqual(BOUNDARIES.features.map((feature) => feature.properties.unit), [...UNITS].sort());
  for (const feature of BOUNDARIES.features) {
    assert.deepEqual(Object.keys(feature.properties), ["unit"]);
    assert.ok(["Polygon", "MultiPolygon"].includes(feature.geometry.type), feature.properties.unit);
  }
});

test("every ring is closed and every point lies in Boston, longitude first", () => {
  for (const feature of BOUNDARIES.features) {
    for (const ring of rings(feature.geometry)) {
      assert.ok(ring.length >= 4, feature.properties.unit);
      assert.deepEqual(ring[0], ring.at(-1), feature.properties.unit);
      for (const [lon, lat] of ring) {
        assert.ok(lon > BOSTON.west && lon < BOSTON.east && lat > BOSTON.south && lat < BOSTON.north,
          `${feature.properties.unit}: ${lon}, ${lat}`);
      }
    }
  }
});

test("the boundaries file stays small: simplified, not the 327 KB source", () => {
  assert.ok(statSync(new URL("neighborhoods.geojson", FRONTEND)).size < 100_000);
});

test("the only outside files are Leaflet 1.9.4 from unpkg, each with an integrity hash", () => {
  const outside = [...HTML.matchAll(/<(?:script|link)\b[^>]*>/g)].map(([tag]) => tag)
    .filter((tag) => /(?:src|href)="https?:/.test(tag));
  assert.equal(outside.length, 2);
  for (const tag of outside) {
    assert.match(tag, /(?:src|href)="https:\/\/unpkg\.com\/leaflet@1\.9\.4\/dist\/leaflet\.(?:js|css)"/);
    assert.match(tag, /integrity="sha256-[A-Za-z0-9+/]{43}="/);
    assert.match(tag, /crossorigin=""/);
  }
});

test("the page shows the Open-Meteo CC BY attribution and the advisory-only note, on the map and on Home", () => {
  assert.match(HTML, /Weather data by <a href="https:\/\/open-meteo\.com\/">Open-Meteo\.com<\/a>/);
  assert.match(HTML, /Weather forecasts by <a href="https:\/\/open-meteo\.com\/">Open-Meteo\.com<\/a>/);
  assert.match(HTML, /<a href="https:\/\/creativecommons\.org\/licenses\/by\/4\.0\/">CC BY 4\.0<\/a>/);
  const advisory = /<strong>Advisory only\.<\/strong> A person reviews every recommendation\./g;
  assert.equal([...HTML.matchAll(advisory)].length, 2);
});

test("Home names the team in its order, and the logo files are small PNGs", () => {
  assert.match(HTML, /Punith, Prit, Srikar, Alekhya, Piyush and Kirtan, for IE7374 MLOps at Northeastern University/);
  const PNG = Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]);
  for (const [file, limit] of [["crestlo-logo.png", 40_000], ["crestlo-mark.png", 12_000]]) {
    const bytes = readFileSync(new URL(file, FRONTEND));
    assert.deepEqual(bytes.subarray(0, 8), PNG, file);
    assert.ok(bytes.length < limit, `${file}: ${bytes.length} bytes`);
  }
});

test("every local file the page loads is in Frontend/", () => {
  const scripts = ["brief.mjs", "charts.mjs", "health.mjs", "history.mjs", "home.mjs", "map.mjs", "research.mjs",
    "views.mjs"].map((file) => read(file)).join("\n");
  // Links within the page (#map) are views, not files.
  const paths = new Set([
    ...[...HTML.matchAll(/(?:src|href)="([^":#][^":]*)"/g)].map((match) => match[1]),
    ...[...scripts.matchAll(/from "\.\/([^"]+)"/g)].map((match) => match[1]),
    ...[...scripts.matchAll(/fetch\("([^"]+)"\)/g)].map((match) => match[1]),
  ]);
  assert.deepEqual([...paths].sort(), [
    "brief.mjs", "charts.mjs", "crestlo-logo.png", "crestlo-mark.png", "forecast.mjs", "health.mjs", "history.mjs",
    "home.mjs", "insights.mjs", "labels.mjs", "map.mjs", "neighborhoods.geojson", "research.mjs", "styles.css",
    "views.mjs",
  ]);
  for (const path of paths) assert.ok(existsSync(new URL(path, FRONTEND)), path);
});

test("no script builds HTML from text: every text goes in with textContent", () => {
  const files = ["brief.mjs", "charts.mjs", "forecast.mjs", "health.mjs", "history.mjs", "home.mjs", "insights.mjs",
    "labels.mjs", "map.mjs", "research.mjs", "views.mjs"];
  for (const file of files) {
    assert.doesNotMatch(read(file), /innerHTML|outerHTML|insertAdjacentHTML|document\.write/, file);
  }
});

test("each tab names the panel it shows, and each panel names its tab", () => {
  const tabs = [...HTML.matchAll(/<button id="tab-([a-z]+)"[^>]*role="tab"[^>]*aria-controls="view-([a-z]+)"/g)];
  assert.deepEqual(tabs.map(([, tab, panel]) => [tab, panel]),
    [["home", "home"], ["map", "map"], ["brief", "brief"], ["history", "history"], ["health", "health"],
      ["research", "research"]]);
  for (const [, name] of tabs) {
    assert.match(HTML, new RegExp(`<section id="view-${name}"[^>]*role="tabpanel"[^>]*aria-labelledby="tab-${name}"`));
  }
});

test("the level colors in styles.css are the map's, LEVEL_COLORS in forecast.mjs", () => {
  const css = read("styles.css");
  const declared = ["low", "near", "flag"].map((name) => css.match(new RegExp(`--${name}:\\s*(#[0-9a-f]{6});`, "i"))?.[1]);
  assert.deepEqual(declared.map((color) => color?.toLowerCase()), LEVEL_COLORS);
});

test("the page asks the routes the web service serves, relative to the page", () => {
  assert.equal(forecastPath("2026-11-26"), "forecasts/2026-11-26");
  assert.equal(briefPath("2026-11-26"), "briefs/2026-11-26");
  assert.equal(HISTORY_PATH, "history");
  const app = read("Serving/src/serving/app.py", REPO);
  for (const route of ["forecasts/{date}", "briefs/{date}", "history"]) {
    assert.ok(app.includes(`@app.get("/${route}")`), route);
  }
});
