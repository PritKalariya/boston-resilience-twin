// Where the map names each neighborhood, and which names fit (#172, #239), the way a street map names
// places: as many as fit without touching, more as the reader zooms in. No DOM and no map library here, so
// Node's test runner checks all of it (Frontend/tests/labels.test.mjs); map.mjs draws the names.

// The search stops when no square left can beat the best point by more than the shape's size / PRECISION (under
// a meter across Dorchester).
const PRECISION = 10000;
// The room kept between two names, in pixels.
export const GAP = 4;

function parts(geometry) {
  return geometry.type === "Polygon" ? [geometry.coordinates] : geometry.coordinates;
}

// A ring's area by the shoelace formula, unsigned.
function area(ring) {
  let sum = 0;
  for (let at = 0; at < ring.length - 1; at += 1) sum += ring[at][0] * ring[at + 1][1] - ring[at + 1][0] * ring[at][1];
  return Math.abs(sum) / 2;
}

// A ring's area centroid, where a tie between two equally deep points is broken.
function centroid(ring) {
  let [x, y, sum] = [0, 0, 0];
  for (let at = 0; at < ring.length - 1; at += 1) {
    const [x1, y1] = ring[at];
    const [x2, y2] = ring[at + 1];
    const cross = x1 * y2 - x2 * y1;
    sum += cross;
    x += (x1 + x2) * cross;
    y += (y1 + y2) * cross;
  }
  return sum === 0 ? ring[0] : [x / (3 * sum), y / (3 * sum)];
}

// How far a point lies from the shape's nearest edge: positive inside, negative outside. One pass over the edges
// finds the nearest one and, by the even-odd rule, whether the point is inside the rings (the outer ring and any
// holes); the rings are closed, so their edges run from each point to the next.
function depth(x, y, rings) {
  let nearest = Infinity;
  let odd = false;
  for (const ring of rings) {
    for (let at = 1; at < ring.length; at += 1) {
      const [ax, ay] = ring[at - 1];
      const [bx, by] = ring[at];
      if ((ay > y) !== (by > y) && x < ((bx - ax) * (y - ay)) / (by - ay) + ax) odd = !odd;
      const dx = bx - ax;
      const dy = by - ay;
      const length = dx * dx + dy * dy;
      const t = length === 0 ? 0 : Math.max(0, Math.min(1, ((x - ax) * dx + (y - ay) * dy) / length));
      const px = ax + t * dx - x;
      const py = ay + t * dy - y;
      nearest = Math.min(nearest, px * px + py * py);
    }
  }
  return odd ? Math.sqrt(nearest) : -Math.sqrt(nearest);
}

// A square of the search, half as wide as h each way from (x, y): its center's depth, and the most depth any of
// its points can have, the center's plus the half-diagonal.
function square(x, y, h, rings) {
  const d = depth(x, y, rings);
  return {x, y, h, d, max: d + h * Math.SQRT2};
}

// The squares still to search, the one that could hold the deepest point on top (a binary heap).
class Squares {
  items = [];

  get size() {
    return this.items.length;
  }

  push(item) {
    const {items} = this;
    let at = items.push(item) - 1;
    while (at > 0 && items[(at - 1) >> 1].max < item.max) {
      items[at] = items[(at - 1) >> 1];
      at = (at - 1) >> 1;
    }
    items[at] = item;
  }

  pop() {
    const {items} = this;
    const top = items[0];
    const last = items.pop();
    if (items.length === 0) return top;
    let at = 0;
    for (let child = 1; child < items.length; child = 2 * at + 1) {
      if (child + 1 < items.length && items[child + 1].max > items[child].max) child += 1;
      if (items[child].max <= last.max) break;
      items[at] = items[child];
      at = child;
    }
    items[at] = last;
    return top;
  }
}

// The point of a neighborhood's largest part that lies farthest from its edges (its pole of inaccessibility, by
// the "polylabel" search), so its name sits in the open middle of a bent shape, never on an edge or outside it.
// The search starts from the centroid and takes a point only when it is deeper by more than rounding, so an even
// shape such as a rectangle is named in its middle. It runs in a frame set on the part's first point, with
// longitude scaled by the cosine of the latitude, so its distances are true. Returns {lat, lng}.
export function labelPoint(geometry) {
  const largest = parts(geometry).reduce((best, part) => (area(part[0]) > area(best[0]) ? part : best));
  const [lon0, lat0] = largest[0][0];
  const scale = Math.cos((lat0 * Math.PI) / 180);
  const rings = largest.map((ring) => ring.map(([lon, lat]) => [(lon - lon0) * scale, lat - lat0]));
  const xs = rings[0].map(([x]) => x);
  const ys = rings[0].map(([, y]) => y);
  const [left, bottom] = [Math.min(...xs), Math.min(...ys)];
  const [width, height] = [Math.max(...xs) - left, Math.max(...ys) - bottom];
  const size = Math.min(width, height);
  const precision = Math.max(width, height) / PRECISION;
  const rounding = 1e-9 * Math.max(width, height);
  let best = square(...centroid(rings[0]), 0, rings);
  const middle = square(left + width / 2, bottom + height / 2, 0, rings);
  if (middle.d > best.d + rounding) best = middle;
  const queue = new Squares();
  for (let x = left; size > 0 && x < left + width; x += size) {
    for (let y = bottom; y < bottom + height; y += size) queue.push(square(x + size / 2, y + size / 2, size / 2, rings));
  }
  while (queue.size > 0) {
    const next = queue.pop();
    if (next.d > best.d + rounding) best = next;
    if (next.max - best.d <= precision) continue;
    const h = next.h / 2;
    for (const [dx, dy] of [[-h, -h], [h, -h], [-h, h], [h, h]]) queue.push(square(next.x + dx, next.y + dy, h, rings));
  }
  return {lat: lat0 + best.y, lng: lon0 + best.x / scale};
}

function touches(a, b, gap) {
  return a.left < b.right + gap && b.left < a.right + gap && a.top < b.bottom + gap && b.top < a.bottom + gap;
}

// Which names fit, as a Set of ids. boxes come in priority order, each {id, x, y, width, height} with (x, y) its
// center in the map's pixels; frame is the map's {width, height}; blocked lists the boxes no name may touch (the
// zoom buttons, the tile credit), each {left, top, right, bottom}. A name is kept when it lies inside the frame,
// touches no blocked box, and keeps GAP pixels from every name kept before it.
export function placeLabels(boxes, frame, blocked = []) {
  const kept = [];
  const shown = new Set();
  for (const {id, x, y, width, height} of boxes) {
    const box = {left: x - width / 2, top: y - height / 2, right: x + width / 2, bottom: y + height / 2};
    const fits = box.left >= 0 && box.top >= 0 && box.right <= frame.width && box.bottom <= frame.height;
    if (!fits || blocked.some((other) => touches(box, other, 0)) || kept.some((other) => touches(box, other, GAP))) {
      continue;
    }
    kept.push(box);
    shown.add(id);
  }
  return shown;
}
