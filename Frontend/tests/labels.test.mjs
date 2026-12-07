// Where the map names each neighborhood, and which names fit (#172, #239): a name sits in the open middle of
// its shape's largest part, and names never touch each other, the map's edge or the zoom buttons.

import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import {test} from "node:test";

import {GAP, labelPoint, placeLabels} from "../labels.mjs";

const BOUNDARIES = JSON.parse(readFileSync(new URL("../neighborhoods.geojson", import.meta.url), "utf8"));
const polygon = (...rings) => ({type: "Polygon", coordinates: rings});
const near = (actual, expected, what) => assert.ok(Math.abs(actual - expected) < 1e-6, `${what}: ${actual}, not ${expected}`);

// The even-odd rule, written again here so the test does not trust the module's own.
function insideRing(lng, lat, ring) {
  let odd = false;
  for (let at = 0, before = ring.length - 1; at < ring.length; before = at, at += 1) {
    const [x1, y1] = ring[at];
    const [x2, y2] = ring[before];
    if ((y1 > lat) !== (y2 > lat) && lng < ((x2 - x1) * (lat - y1)) / (y2 - y1) + x1) odd = !odd;
  }
  return odd;
}

test("a rectangle is named at its middle, however long it is", () => {
  const wide = labelPoint(polygon([[-71.2, 42.3], [-71.0, 42.3], [-71.0, 42.35], [-71.2, 42.35], [-71.2, 42.3]]));
  near(wide.lng, -71.1, "wide, longitude");
  near(wide.lat, 42.325, "wide, latitude");
  const tall = labelPoint(polygon([[-71.1, 42.2], [-71.08, 42.2], [-71.08, 42.4], [-71.1, 42.4], [-71.1, 42.2]]));
  near(tall.lng, -71.09, "tall, longitude");
  near(tall.lat, 42.3, "tall, latitude");
});

test("a bent shape is named inside it, in its roomiest spot, not at the corner its bounding box centers on", () => {
  // An L of three unit squares: its bounding box's center, (1, 1), is the inner corner, on the edge. The point
  // farthest from every edge is in the corner square, 2 - √2 (0.586) from the two outer edges and from the
  // inner corner, which beats the 0.5 of an arm's middle line.
  const ell = [[0, 0], [2, 0], [2, 1], [1, 1], [1, 2], [0, 2], [0, 0]];
  const point = labelPoint(polygon(ell));
  assert.ok(insideRing(point.lng, point.lat, ell), JSON.stringify(point));
  assert.ok(Math.abs(point.lng - (2 - Math.SQRT2)) < 1e-3, JSON.stringify(point));
  assert.ok(Math.abs(point.lat - (2 - Math.SQRT2)) < 1e-3, JSON.stringify(point));
});

test("a shape in several parts is named in its largest part", () => {
  const islands = {type: "MultiPolygon", coordinates: [
    [[[0, 0], [0.1, 0], [0.1, 0.1], [0, 0.1], [0, 0]]],
    [[[1, 1], [2, 1], [2, 2], [1, 2], [1, 1]]],
    [[[3, 0], [3.2, 0], [3.2, 0.2], [3, 0.2], [3, 0]]],
  ]};
  const point = labelPoint(islands);
  near(point.lng, 1.5, "longitude");
  near(point.lat, 1.5, "latitude");
});

test("every Boston neighborhood is named at a point inside its own boundary", () => {
  for (const feature of BOUNDARIES.features) {
    const {unit} = feature.properties;
    const point = labelPoint(feature.geometry);
    const outers = feature.geometry.type === "Polygon"
      ? [feature.geometry.coordinates[0]] : feature.geometry.coordinates.map((part) => part[0]);
    assert.ok(outers.some((ring) => insideRing(point.lng, point.lat, ring)), `${unit}: ${JSON.stringify(point)}`);
  }
});

test("names are kept in priority order; one that touches a kept name, the map's edge or the buttons is left out", () => {
  const frame = {width: 300, height: 200};
  const name = (id, x, y) => ({id, x, y, width: 60, height: 16});
  const buttons = {left: 240, top: 160, right: 300, bottom: 200};
  const shown = placeLabels([
    name("first", 100, 100),
    name("touching", 130, 104),
    name("clear", 200, 100),
    name("off the edge", 290, 50),
    name("on the buttons", 260, 180),
  ], frame, [buttons]);
  assert.deepEqual([...shown], ["first", "clear"]);
  // Of two that touch, the one asked first stays.
  assert.deepEqual([...placeLabels([name("touching", 130, 104), name("first", 100, 100)], frame)], ["touching"]);
  // GAP pixels apart is enough; one pixel less is not. The first name's right edge is at 130.
  assert.deepEqual([...placeLabels([name("a", 100, 100), name("b", 130 + GAP + 30, 100)], frame)], ["a", "b"]);
  assert.deepEqual([...placeLabels([name("a", 100, 100), name("b", 130 + GAP - 1 + 30, 100)], frame)], ["a"]);
  assert.deepEqual([...placeLabels([], frame)], []);
});
