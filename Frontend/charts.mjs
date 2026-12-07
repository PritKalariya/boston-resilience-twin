// History's charts (#172, #239), built with createElementNS and textContent. The daily chart draws storm
// requests a day against the usual level, and under it, on the same days, how many neighborhoods were in surge:
// one x axis, and the strip keeps its own small scale rather than a second y axis on the same plot. One crosshair
// and hover card serve both, by pointer or by the arrow keys. The heatmap is a table, so its numbers read without
// the colors. The rules (ticks, the hover card's lines, the steps) are in insights.mjs; the colors are styles.css's
// --series-* and --heat-*, checked with the dataviz palette validator.

import {dayTip, grouped, xTicks, yTicks} from "./insights.mjs";

const SVG = "http://www.w3.org/2000/svg";
// The layout in CSS pixels: the SVG is drawn at its frame's width, so one unit is one pixel.
const SIZE = {left: 48, right: 10, top: 10, line: 250, gap: 40, strip: 48, axis: 26};
const LABEL_GAP = 44; // the least room between two x labels' middles
const MOVES = {ArrowLeft: -1, ArrowRight: 1, PageUp: -30, PageDown: 30};

function shape(tag, attributes = {}, text = "") {
  const node = document.createElementNS(SVG, tag);
  for (const [key, value] of Object.entries(attributes)) node.setAttribute(key, String(value));
  if (text) node.textContent = text;
  return node;
}

function element(tag, text = "", className = "") {
  const node = document.createElement(tag);
  if (text) node.textContent = text;
  if (className) node.className = className;
  return node;
}

// The x labels that fit, left to right: every January first, then the others with room around them.
function fitTicks(ticks, x) {
  const kept = [];
  const ordered = [...ticks.filter((tick) => /^\d{4}$/.test(tick.label)), ...ticks.filter((tick) => !/^\d{4}$/.test(tick.label))];
  for (const tick of ordered) {
    if (kept.every((other) => Math.abs(x(other.index) - x(tick.index)) >= LABEL_GAP)) kept.push(tick);
  }
  return kept.sort((a, b) => a.index - b.index);
}

// Draws the daily chart into `frame` at the frame's width. The frame takes keyboard focus; its arrow keys move
// the crosshair a day, Page Up and Page Down 30 days, Home and End to the ends, and a live region says the day.
export function drawDaily(frame, {rows, units, range}) {
  const width = Math.max(300, Math.floor(frame.clientWidth));
  const count = rows.length;
  const plot = width - SIZE.left - SIZE.right;
  const x = (index) => SIZE.left + (count === 1 ? plot / 2 : (index * plot) / (count - 1));
  const ticks = yTicks(Math.max(...rows.map(([, requests, usual]) => Math.max(requests, usual))));
  const top = ticks.at(-1);
  const lineBottom = SIZE.top + SIZE.line;
  const y = (value) => lineBottom - (value / top) * SIZE.line;
  const stripTop = lineBottom + SIZE.gap;
  const stripBottom = stripTop + SIZE.strip;
  const barTop = (surge) => stripBottom - (surge / units) * SIZE.strip;
  const height = stripBottom + SIZE.axis;
  const chart = shape("svg", {viewBox: `0 0 ${width} ${height}`, width, height, class: "daily", "aria-hidden": "true"});

  const axes = shape("g");
  const across = {x1: SIZE.left, x2: width - SIZE.right};
  for (const tick of ticks) {
    axes.append(shape("line", {...across, y1: y(tick), y2: y(tick), class: tick === 0 ? "baseline" : "gridline"}),
      shape("text", {x: SIZE.left - 8, y: y(tick), class: "tick tick-y"}, grouped(tick)));
  }
  axes.append(shape("text", {x: SIZE.left, y: stripTop - 12, class: "strip-title"}, `Neighborhoods in surge, of ${units}`),
    shape("line", {...across, y1: stripTop, y2: stripTop, class: "gridline"}),
    shape("line", {...across, y1: stripBottom, y2: stripBottom, class: "baseline"}),
    shape("text", {x: SIZE.left - 8, y: stripTop, class: "tick tick-y"}, String(units)),
    shape("text", {x: SIZE.left - 8, y: stripBottom, class: "tick tick-y"}, "0"));
  for (const {index, label} of fitTicks(xTicks(rows, range), x)) {
    axes.append(shape("text", {x: x(index), y: height - 6, class: "tick tick-x"}, label));
  }

  const line = (column) => rows.map((row, index) => `${index === 0 ? "M" : "L"}${x(index).toFixed(1)} `
    + `${y(row[column]).toFixed(1)}`).join("");
  const bars = rows.map((row, index) => (row[3] > 0
    ? `M${x(index).toFixed(1)} ${stripBottom}V${barTop(row[3]).toFixed(1)}` : "")).join("");
  const slot = plot / Math.max(count - 1, 1);
  chart.append(axes, shape("path", {d: line(2), class: "series-usual"}), shape("path", {d: line(1), class: "series-requests"}),
    shape("path", {d: bars, class: "series-surge", "stroke-width": Math.max(1, Math.min(4, slot - 1)).toFixed(1)}));

  // The crosshair, its dots and the hit area, which is the whole plot: a reader aims at a day, not at a line.
  const cross = shape("g", {class: "cross", visibility: "hidden"});
  const rule = shape("line", {y1: SIZE.top, y2: stripBottom, class: "cross-rule"});
  const dots = {
    usual: shape("circle", {r: 4, class: "dot dot-usual"}),
    requests: shape("circle", {r: 4, class: "dot dot-requests"}),
    surge: shape("circle", {r: 4, class: "dot dot-surge"}),
  };
  cross.append(rule, dots.usual, dots.requests, dots.surge);
  const hit = shape("rect", {x: SIZE.left - 6, y: SIZE.top, width: plot + 12, height: stripBottom - SIZE.top, class: "hit"});
  chart.append(cross, hit);

  const tip = element("div", "", "chart-tip");
  tip.hidden = true;
  const said = element("p", "", "sr-only");
  said.setAttribute("aria-live", "polite");
  let at = count - 1;

  function show(index, announce) {
    at = index;
    const [, requests, usual, surge] = rows[index];
    const cx = x(index).toFixed(1);
    rule.setAttribute("x1", cx);
    rule.setAttribute("x2", cx);
    for (const [key, cy] of [["usual", y(usual)], ["requests", y(requests)], ["surge", barTop(surge)]]) {
      dots[key].setAttribute("cx", cx);
      dots[key].setAttribute("cy", cy.toFixed(1));
    }
    cross.setAttribute("visibility", "visible");
    const card = dayTip(rows[index], units);
    tip.replaceChildren(element("p", card.date, "tip-date"), ...card.lines.map(({key, value, words}) => {
      const row = element("p", "", "tip-line");
      row.append(element("span", "", `tip-key key-${key}`), element("strong", value), ` ${words}`);
      return row;
    }));
    tip.hidden = false;
    const right = Number(cx) + 16;
    tip.style.left = `${Math.max(0, right + tip.offsetWidth <= width ? right : Number(cx) - 16 - tip.offsetWidth)}px`;
    if (announce) said.textContent = `${card.date}: ${card.lines.map(({value, words}) => `${value} ${words}`).join(", ")}.`;
  }

  function hide() {
    cross.setAttribute("visibility", "hidden");
    tip.hidden = true;
  }

  hit.addEventListener("pointermove", (event) => {
    const box = chart.getBoundingClientRect();
    const position = ((event.clientX - box.left) * (width / box.width) - SIZE.left) / plot;
    show(Math.min(count - 1, Math.max(0, Math.round(position * (count - 1)))), false);
  });
  hit.addEventListener("pointerleave", () => {
    if (document.activeElement !== frame) hide();
  });
  frame.onfocus = () => show(at, true);
  frame.onblur = hide;
  frame.onkeydown = (event) => {
    let next = null;
    if (Object.hasOwn(MOVES, event.key)) next = at + MOVES[event.key];
    if (event.key === "Home") next = 0;
    if (event.key === "End") next = count - 1;
    if (next === null) return;
    event.preventDefault();
    show(Math.min(count - 1, Math.max(0, next)), true);
  };
  frame.replaceChildren(chart, tip, said);
}

// The heatmap as a table: a row per neighborhood, a column per year, each cell its surge days on its step's color,
// and each row's total. Pointing at a cell lights its neighborhood and its year.
export function heatTable(view) {
  const table = element("table", "", "heat");
  table.append(element("caption", "Surge days each year for each neighborhood, and each neighborhood's total", "sr-only"));
  const headRow = element("tr");
  for (const [text, className] of [["Neighborhood", "heat-unit"], ...view.years.map((year) => [year, "heat-year"]),
    ["Total", "heat-total"]]) {
    const cell = element("th", text, className);
    cell.scope = "col";
    headRow.append(cell);
  }
  const head = element("thead");
  head.append(headRow);
  const body = element("tbody");
  for (const row of view.rows) {
    const line = element("tr");
    const name = element("th", row.unit, "heat-unit");
    name.scope = "row";
    line.append(name, ...row.cells.map((cell) => element("td", String(cell.value), `heat-cell heat-${cell.step}`)),
      element("td", grouped(row.total), "heat-total"));
    body.append(line);
  }
  table.append(head, body);
  const light = (target, on) => {
    const cell = target instanceof Element ? target.closest(".heat-cell") : null;
    if (!cell) return;
    cell.classList.toggle("is-on", on);
    cell.parentElement.classList.toggle("is-lit", on);
    headRow.cells[cell.cellIndex].classList.toggle("is-lit", on);
  };
  table.addEventListener("pointerover", (event) => light(event.target, true));
  table.addEventListener("pointerout", (event) => light(event.target, false));
  return table;
}

// The heatmap's key: a swatch for each step and its words. The table holds every number, so the key is only for
// the eye.
export function heatLegend(words) {
  const list = element("ul", "", "heat-legend");
  list.setAttribute("aria-hidden", "true");
  words.forEach((word, step) => {
    const item = element("li");
    item.append(element("span", "", `heat-swatch heat-${step}`), word);
    list.append(item);
  });
  return list;
}
