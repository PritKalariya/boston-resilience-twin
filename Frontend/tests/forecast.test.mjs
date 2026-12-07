// The map page's data loading (#172): the D5 forecast fixture, a missing date and every other answer
// GET /forecasts/{date} gives (Serving/README.md, "Endpoints"), against a stand-in for fetch.

import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import {test} from "node:test";

import {
  LEVEL_COLORS, LEVEL_NAMES, addDays, barScale, bostonToday, bostonTomorrow, cardLead, chance, chanceLine,
  cutIsExact, cutText, dateLabel, dateShort, exactNote, failureTitle, flaggedLink, forecastLine, headline,
  heroCount, isDate, issuedLabel, issuedText, legend, loadForecast, loadInitial, modelText, probabilityText,
  resultLine, rowsProblem, thresholdLabel, traceLine,
} from "../forecast.mjs";

const REPO = new URL("../../", import.meta.url);
const readJson = (path) => JSON.parse(readFileSync(new URL(path, REPO), "utf8"));
const FIXTURE_DATE = "2026-11-26";
const FIXTURE = readJson(`docs/contracts/fixtures/forecasts/${FIXTURE_DATE}.records.json`);
const UNITS = readJson("docs/contracts/schemas/forecast-row.schema.json").$defs.unit.enum;
// 3:00 PM in Boston on 2026-11-25: today is the 25th and tomorrow the fixture's date.
const NOW = new Date("2026-11-25T20:00:00Z");
// The live model's threshold (model version 1), which one decimal rounds up to 9.6%.
const REAL_THRESHOLD = 0.0959946834206164;

// Answers like the web service: 200 with the rows for a known path, else its 404.
function service(answers = {}) {
  const calls = [];
  async function fetchImpl(path) {
    calls.push(path);
    const date = path.split("/").pop();
    const [status, body] = answers[path] ?? [404, {detail: `no forecast for ${date}`}];
    const text = typeof body === "string" ? body : JSON.stringify(body);
    return new Response(text, {status, headers: {"content-type": "application/json"}});
  }
  return {fetchImpl, calls};
}

function rowsFor(date) {
  return FIXTURE.map((row) => ({...row, forecast_date: date, as_of: addDays(date, -1)}));
}

function copyRows() {
  return FIXTURE.map((row) => ({...row}));
}

// The fixture's rows under another threshold, with chances set per unit and every prediction recomputed, as the
// evening run writes them: prediction is probability >= threshold.
function rowsWith(threshold, chances = {}) {
  return FIXTURE.map((row) => {
    const probability = chances[row.unit] ?? row.probability;
    return {...row, threshold, probability, prediction: probability >= threshold ? 1 : 0};
  });
}

// A quiet day: every neighborhood at 0.5% but the ones named, all under the threshold.
function quietRows(threshold, chances = {}) {
  return rowsWith(threshold, {...Object.fromEntries(UNITS.map((unit) => [unit, 0.005])), ...chances});
}

async function summaryOf(rows) {
  const {fetchImpl} = service({[`forecasts/${FIXTURE_DATE}`]: [200, rows]});
  const result = await loadForecast(FIXTURE_DATE, {units: UNITS, fetchImpl, now: NOW});
  assert.equal(result.ok, true, result.message);
  return result.forecast;
}

const rowOf = (forecast, unit) => forecast.rows.find((row) => row.unit === unit);

test("the fixture date loads: 24 rows, the date, the model version, the threshold and 3 flagged", async () => {
  const {fetchImpl, calls} = service({[`forecasts/${FIXTURE_DATE}`]: [200, FIXTURE]});
  const result = await loadForecast(FIXTURE_DATE, {units: UNITS, fetchImpl, now: NOW});

  assert.equal(result.ok, true);
  assert.deepEqual(calls, ["forecasts/2026-11-26"]);
  const forecast = result.forecast;
  assert.equal(forecast.date, "2026-11-26");
  assert.equal(forecast.asOf, "2026-11-25");
  assert.equal(forecast.modelVersion, "1");
  assert.equal(forecast.threshold, 0.096);
  assert.equal(forecast.rows.length, 24);
  assert.equal(forecast.flagged, 3);
  assert.equal(heroCount(forecast), "3 of 24");
  assert.equal(headline(forecast), "3 of 24 neighborhoods flagged");
  assert.equal(dateLabel(forecast.date), "Thursday, November 26, 2026");
  assert.equal(dateShort(forecast.date), "Thu, Nov 26, 2026");
  assert.equal(forecastLine(forecast.date), "Forecast for Thursday, November 26");
  assert.equal(issuedText(forecast), "Issued Wednesday, November 25, 6:41 PM, Boston time");
  assert.equal(modelText(forecast), "Model version 1");
  assert.equal(traceLine(forecast), "Model version 1 · run 3f9a1c07 · data 7ea796239d55");
});

test("rows come highest chance first, each with its level, flag and printed chance", async () => {
  const {fetchImpl} = service({[`forecasts/${FIXTURE_DATE}`]: [200, FIXTURE]});
  const {forecast} = await loadForecast(FIXTURE_DATE, {units: UNITS, fetchImpl, now: NOW});

  const top = forecast.rows.slice(0, 5).map(({unit, text, flagged, level, status}) => [unit, text, flagged, level, status]);
  assert.deepEqual(top, [
    ["Dorchester", "18.7%", true, 2, "Flagged"],
    ["Roxbury", "14.2%", true, 2, "Flagged"],
    ["Mattapan", "9.6%", true, 2, "Flagged"], // exactly on the threshold: flagged, as the contract's >= says
    ["Hyde Park", "9.58%", false, 1, "Below flag threshold"], // just under it: an extra decimal keeps it off 9.6%
    ["Mission Hill", "6.0%", false, 1, "Below flag threshold"],
  ]);
  assert.equal(cardLead(rowOf(forecast, "Hyde Park")), "Hyde Park · Below flag threshold · 9.58% chance");
  assert.equal(cardLead(rowOf(forecast, "Mattapan")), "Mattapan · Flagged · 9.6% chance");
  assert.ok(forecast.rows.every((row) => row.note === ""), "the fixture's exact threshold needs no note");
  const levels = forecast.rows.map((row) => row.level);
  assert.deepEqual([0, 1, 2].map((level) => levels.filter((value) => value === level).length), [15, 6, 3]);
  assert.deepEqual(forecast.rows.filter((row) => row.flagged).map((row) => row.unit).sort(),
    FIXTURE.filter((row) => row.prediction === 1).map((row) => row.unit).sort());
});

test("a missing date shows a clear message instead of a map", async () => {
  const {fetchImpl, calls} = service();
  const result = await loadForecast("1999-01-01", {units: UNITS, fetchImpl, now: NOW});

  assert.equal(result.ok, false);
  assert.equal(result.kind, "missing");
  assert.deepEqual(calls, ["forecasts/1999-01-01"]);
  assert.equal(result.message,
    "There is no forecast for Friday, January 1, 1999. Forecasts exist only for days the evening run ran.");
});

test("a missing tomorrow says the evening run has not published it, a later day that it is too early", async () => {
  const {fetchImpl} = service();
  const tomorrow = await loadForecast("2026-11-26", {units: UNITS, fetchImpl, now: NOW});
  const later = await loadForecast("2026-12-25", {units: UNITS, fetchImpl, now: NOW});

  assert.equal(tomorrow.message, "The forecast for Thursday, November 26, 2026 is not published yet. "
    + "The evening run makes it after 6:05 PM Boston time.");
  assert.equal(later.message,
    "There is no forecast for Friday, December 25, 2026 yet. Forecasts are made one evening ahead.");
});

test("a string that is not a date is never sent, and the route's 422 reads the same", async () => {
  const {fetchImpl, calls} = service({"forecasts/0000-01-01": [422, {detail: [{path: "/date", message: "x"}]}]});
  const local = await loadForecast("2026-02-30", {units: UNITS, fetchImpl, now: NOW});
  const remote = await loadForecast("0000-01-01", {units: UNITS, fetchImpl, now: NOW});

  assert.deepEqual(calls, ["forecasts/0000-01-01"]);
  assert.equal(local.kind, "bad-date");
  assert.equal(local.message,
    '"2026-02-30" is not a date. Pick one with the date control, or end the link with ?date=YYYY-MM-DD.');
  assert.equal(remote.kind, "bad-date");
});

test("a server error, a storage error and no answer at all each get their own message", async () => {
  const {fetchImpl} = service({
    "forecasts/2026-11-26": [502, {detail: "cannot read forecasts: DefaultCredentialsError"}],
    "forecasts/2026-11-27": [500, {detail: "internal error"}],
  });
  const storage = await loadForecast("2026-11-26", {units: UNITS, fetchImpl, now: NOW});
  const server = await loadForecast("2026-11-27", {units: UNITS, fetchImpl, now: NOW});
  const offline = await loadForecast("2026-11-26", {
    units: UNITS, now: NOW, fetchImpl: async () => { throw new TypeError("Failed to fetch"); },
  });

  assert.equal(storage.kind, "server");
  assert.equal(storage.message, "The forecast service could not read the forecast for Thursday, November 26, 2026 "
    + "(error 502). Try again in a few minutes.");
  assert.equal(server.kind, "server");
  assert.match(server.message, /\(error 500\)/);
  assert.equal(offline.kind, "network");
  assert.equal(offline.message, "The forecast service could not be reached, so the forecast for Thursday, "
    + "November 26, 2026 cannot be shown. Try again later.");
});

test("a 200 that is not JSON or not rows is refused with the reason", async () => {
  const {fetchImpl} = service({
    "forecasts/2026-11-26": [200, "<html>not json</html>"],
    "forecasts/2026-11-27": [200, {detail: "a body that is not a list"}],
  });
  const text = await loadForecast("2026-11-26", {units: UNITS, fetchImpl, now: NOW});
  const object = await loadForecast("2026-11-27", {units: UNITS, fetchImpl, now: NOW});

  assert.equal(text.kind, "malformed");
  assert.equal(text.message, "The forecast for Thursday, November 26, 2026 cannot be shown: the answer is not JSON.");
  assert.equal(object.message,
    "The forecast for Friday, November 27, 2026 cannot be shown: the answer is not a list of rows.");
});

test("rows that break the forecast file contract are refused, each with its reason", () => {
  const cases = [
    ["a row missing", (rows) => rows.slice(1), "23 rows, not 24"],
    ["no rows", () => [], "0 rows, not 24"],
    ["a row that is not an object", (rows) => [null, ...rows.slice(1)], "a row is not an object"],
    ["an unknown neighborhood", (rows) => { rows[0].unit = "Atlantis"; return rows; }, 'unknown neighborhood "Atlantis"'],
    ["a neighborhood twice", (rows) => { rows[1].unit = rows[0].unit; return rows; }, "Allston appears twice"],
    ["a probability above 1", (rows) => { rows[0].probability = 1.5; return rows; },
      "Allston: the probability is not between 0 and 1"],
    ["a prediction that is not 0 or 1", (rows) => { rows[0].prediction = "0"; return rows; },
      "Allston: the prediction is not 0 or 1"],
    ["rows with two thresholds", (rows) => { rows[5].threshold = 0.2; return rows; }, "the rows disagree on threshold"],
    ["rows for another date", () => rowsFor("2026-11-27"), 'the rows are for "2026-11-27", not 2026-11-26'],
    ["an as_of that is not the evening before", (rows) => rows.map((row) => ({...row, as_of: "2026-11-24"})),
      'as_of is "2026-11-24", not the evening before'],
    ["a threshold above 1", (rows) => rows.map((row) => ({...row, threshold: 2})), "the threshold is not between 0 and 1"],
    ["no model version", (rows) => rows.map((row) => ({...row, model_version: ""})), "model_version is missing"],
    ["a local time", (rows) => rows.map((row) => ({...row, issued_at_utc: "2026-11-25T18:41:07-05:00"})),
      "issued_at_utc is not a UTC time"],
    ["a flag that disagrees with its probability", (rows) => {
      rows.find((row) => row.unit === "Hyde Park").prediction = 1;
      return rows;
    }, "Hyde Park: the prediction disagrees with probability >= threshold"],
  ];
  assert.equal(rowsProblem(copyRows(), FIXTURE_DATE, UNITS), "");
  for (const [name, mutate, reason] of cases) {
    assert.equal(rowsProblem(mutate(copyRows()), FIXTURE_DATE, UNITS), reason, name);
  }
});

test("a contract break reaches the page as a malformed forecast with its reason", async () => {
  const {fetchImpl} = service({[`forecasts/${FIXTURE_DATE}`]: [200, FIXTURE.slice(1)]});
  const result = await loadForecast(FIXTURE_DATE, {units: UNITS, fetchImpl, now: NOW});

  assert.equal(result.kind, "malformed");
  assert.equal(result.message, "The forecast for Thursday, November 26, 2026 cannot be shown: 23 rows, not 24.");
});

test("without ?date= the page asks for tomorrow on the Boston calendar", async () => {
  const {fetchImpl, calls} = service({"forecasts/2026-11-26": [200, FIXTURE]});
  const result = await loadInitial("", {units: UNITS, fetchImpl, now: NOW});

  assert.equal(result.ok, true);
  assert.equal(result.date, "2026-11-26");
  assert.equal(result.notice, undefined);
  assert.deepEqual(calls, ["forecasts/2026-11-26"]);
});

test("before the evening run, the page shows today's forecast with a note", async () => {
  const {fetchImpl, calls} = service({"forecasts/2026-11-25": [200, rowsFor("2026-11-25")]});
  const result = await loadInitial("", {units: UNITS, fetchImpl, now: NOW});

  assert.equal(result.ok, true);
  assert.equal(result.date, "2026-11-25");
  assert.equal(result.forecast.date, "2026-11-25");
  assert.equal(result.notice, "The forecast for Thursday, November 26, 2026 is not published yet: the evening run "
    + "makes it after 6:05 PM Boston time. This is today's forecast.");
  assert.deepEqual(calls, ["forecasts/2026-11-26", "forecasts/2026-11-25"]);
});

test("with neither day published, or tomorrow failing, the page says why for tomorrow", async () => {
  const none = service();
  const missing = await loadInitial("", {units: UNITS, fetchImpl: none.fetchImpl, now: NOW});
  const broken = service({"forecasts/2026-11-26": [502, {detail: "x"}], "forecasts/2026-11-25": [200, rowsFor("2026-11-25")]});
  const failed = await loadInitial("", {units: UNITS, fetchImpl: broken.fetchImpl, now: NOW});

  assert.equal(missing.kind, "missing");
  assert.equal(missing.date, "2026-11-26");
  assert.deepEqual(none.calls, ["forecasts/2026-11-26", "forecasts/2026-11-25"]);
  assert.equal(failed.kind, "server");
  assert.deepEqual(broken.calls, ["forecasts/2026-11-26"]); // only a missing forecast falls back
});

test("a link with ?date= shows exactly that date, with no fallback", async () => {
  const {fetchImpl, calls} = service({"forecasts/2026-11-25": [200, rowsFor("2026-11-25")]});
  const result = await loadInitial("?date=1999-01-01", {units: UNITS, fetchImpl, now: NOW});
  const empty = await loadInitial("?date=", {units: UNITS, fetchImpl, now: NOW});

  assert.equal(result.kind, "missing");
  assert.equal(empty.kind, "bad-date");
  assert.deepEqual(calls, ["forecasts/1999-01-01"]);
});

test("tomorrow is a Boston day across midnight and both clock changes", () => {
  const boston = (utc) => bostonToday(new Date(utc));
  assert.equal(boston("2026-11-26T04:59:59Z"), "2026-11-25"); // 11:59 PM EST
  assert.equal(boston("2026-11-26T05:00:00Z"), "2026-11-26");
  assert.equal(boston("2026-03-08T04:59:59Z"), "2026-03-07"); // the night clocks spring forward
  assert.equal(boston("2026-03-09T03:59:59Z"), "2026-03-08"); // 11:59 PM EDT
  assert.equal(boston("2026-03-09T04:00:00Z"), "2026-03-09");
  assert.equal(boston("2026-11-01T03:59:59Z"), "2026-10-31"); // the night clocks fall back
  assert.equal(boston("2026-11-02T04:59:59Z"), "2026-11-01");
  assert.equal(bostonTomorrow(new Date("2026-12-31T23:30:00Z")), "2027-01-01"); // 6:30 PM on New Year's Eve
  assert.equal(bostonTomorrow(NOW), "2026-11-26");
});

test("dates: real YYYY-MM-DD only, and day arithmetic across months, years and leap days", () => {
  for (const good of ["2026-11-26", "2028-02-29", "2026-12-31"]) assert.equal(isDate(good), true, good);
  for (const bad of ["2026-02-29", "2026-13-01", "2026-11-31", "2026-1-01", "26-11-26", " 2026-11-26",
    "2026-11-26T00:00", "２０２６-11-26", 20261126, null, undefined]) {
    assert.equal(isDate(bad), false, String(bad));
  }
  assert.equal(addDays("2026-12-31", 1), "2027-01-01");
  assert.equal(addDays("2028-02-28", 1), "2028-02-29");
  assert.equal(addDays("2026-03-01", -1), "2026-02-28");
  assert.equal(issuedLabel("2026-07-01T22:30:00Z"), "Jul 1, 2026, 6:30 PM EDT");
});

test("a printed chance never lands on the wrong side of a printed cut-off", () => {
  assert.equal(probabilityText(0.0958, 0.096), "9.58%");
  assert.equal(probabilityText(0.096, 0.096), "9.6%");
  assert.equal(probabilityText(0.0479, 0.096), "4.79%");
  assert.equal(probabilityText(0.048, 0.096), "4.8%");
  assert.equal(probabilityText(0.0117, 0.096), "1.2%");
  assert.equal(probabilityText(0.09649, 0.0965), "9.6%"); // 9.6% is already under the printed 9.7%
  assert.equal(cutText(0.096), "9.6%");
  assert.equal(cutText(0.0965), "9.7%"); // cut-offs print with one decimal
  assert.equal(cutText(0.0963456), "9.6%");
  assert.equal(cutIsExact(0.096), true);
  assert.equal(cutIsExact(REAL_THRESHOLD), false);
});

test("the live threshold: a chance at it prints 9.6% and is flagged, one just below prints 9.59%", async () => {
  const forecast = await summaryOf(rowsWith(REAL_THRESHOLD, {Mattapan: REAL_THRESHOLD, "Hyde Park": 0.0959}));
  const at = rowOf(forecast, "Mattapan");
  const below = rowOf(forecast, "Hyde Park");
  assert.deepEqual([at.text, at.flagged, at.status, at.note], ["9.6%", true, "Flagged", ""]);
  assert.deepEqual([below.text, below.flagged, below.status, below.note], ["9.59%", false, "Below flag threshold", ""]);
  assert.equal(cardLead(below), "Hyde Park · Below flag threshold · 9.59% chance");
  // Very close below the threshold, and just under half of it: rule 1 still finds a side, with three decimals.
  assert.deepEqual(chance(0.09599, REAL_THRESHOLD), {text: "9.599%", rule: 1, digits: 3});
  assert.deepEqual(chance(0.04799, REAL_THRESHOLD), {text: "4.799%", rule: 1, digits: 3});
});

test("a threshold that rounds down past a chance: rule 2 prints 9.62%, and the card names the 9.64% threshold", async () => {
  // 0.0964 prints ≈ 9.6%, so 0.0962 is on the flag side of every printed decimal of it; the exact cut-off is not.
  assert.deepEqual(chance(0.0962, 0.0964), {text: "9.62%", rule: 2, digits: 2});
  const forecast = await summaryOf(rowsWith(0.0964, {"Hyde Park": 0.0962}));
  const row = rowOf(forecast, "Hyde Park");
  assert.deepEqual([row.text, row.flagged, row.status], ["9.62%", false, "Below flag threshold"]);
  assert.equal(chanceLine(row), "9.62% chance · Below the 9.64% flag threshold");
  assert.equal(cardLead(row), "Hyde Park · Below flag threshold · 9.62% chance · Below the 9.64% flag threshold");
  assert.equal(thresholdLabel(0.0964), "Flagged at ≈ 9.6% or more");
  // The same rule just under half the threshold; just over it, or at a threshold that rounds up, rule 1 holds.
  assert.equal(exactNote(0.0481, 0.0964), "Below 4.82%, half the flag threshold");
  assert.equal(exactNote(0.0483, 0.0964), "");
  assert.deepEqual(chance(0.09652, 0.09651), {text: "9.7%", rule: 1, digits: 1});
  assert.equal(exactNote(0.09652, 0.09651), "");
});

test("the legend names the three levels by the threshold, darkest for flagged", () => {
  assert.deepEqual(legend(0.096).map(({level, label}) => [level, label]), [
    [2, "Flagged: 9.6% or more"],
    [1, "Below flag threshold: 4.8% to under 9.6%"],
    [0, "Low: under 4.8%"],
  ]);
  assert.deepEqual(legend(0.096).map(({name, range, color}) => [name, range, color]), [
    ["Flagged", "9.6% or more", LEVEL_COLORS[2]],
    ["Below flag threshold", "4.8% to under 9.6%", LEVEL_COLORS[1]],
    ["Low", "under 4.8%", LEVEL_COLORS[0]],
  ]);
  assert.deepEqual(legend(REAL_THRESHOLD).map(({label}) => label), [
    "Flagged: ≈ 9.6% or more", "Below flag threshold: 4.8% to under 9.6%", "Low: under 4.8%",
  ]);
  // One hue, light to dark: each level's fill has a lower luminance than the one below it.
  const luminance = (hex) => {
    const [r, g, b] = [1, 3, 5].map((at) => Number.parseInt(hex.slice(at, at + 2), 16) / 255)
      .map((c) => (c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4));
    return 0.2126 * r + 0.7152 * g + 0.0722 * b;
  };
  const values = LEVEL_COLORS.map(luminance);
  assert.ok(values[0] > values[1] && values[1] > values[2], String(values));
});

test("bars run to twice the threshold, or to a storm day's top chance, with the threshold's tick", async () => {
  const quiet = service({[`forecasts/${FIXTURE_DATE}`]: [200, FIXTURE]});
  const {forecast} = await loadForecast(FIXTURE_DATE, {units: UNITS, fetchImpl: quiet.fetchImpl, now: NOW});
  assert.equal(forecast.tick, 0.5); // the fixture's top chance, 0.1873, is under twice its threshold
  const share = Object.fromEntries(forecast.rows.map((row) => [row.unit, row.share]));
  assert.equal(share.Dorchester, 0.1873 / 0.192);
  assert.equal(share["Harbor Islands"], 0.0113 / 0.192);

  const stormRows = copyRows().map((row) => (row.unit === "Dorchester" ? {...row, probability: 0.6} : row));
  const storm = service({[`forecasts/${FIXTURE_DATE}`]: [200, stormRows]});
  const {forecast: stormy} = await loadForecast(FIXTURE_DATE, {units: UNITS, fetchImpl: storm.fetchImpl, now: NOW});
  assert.equal(stormy.tick, 0.096 / 0.6);
  assert.equal(stormy.rows[0].share, 1);
  assert.ok(stormy.rows.every((row) => row.share >= 0 && row.share <= 1));
  assert.equal(barScale([], 0), 1); // nothing to scale: the full width is 1, never 0
});

test("each level has a name, each failure a card title, and the threshold a label", () => {
  assert.deepEqual(LEVEL_NAMES, ["Low", "Below flag threshold", "Flagged"]);
  assert.equal(thresholdLabel(0.096), "Flagged at 9.6% or more");
  assert.equal(thresholdLabel(REAL_THRESHOLD), "Flagged at ≈ 9.6% or more");
  assert.deepEqual(["missing", "bad-date", "server", "network", "malformed", "unknown"].map(failureTitle), [
    "No forecast to show", "That date is not valid", "The forecast could not be read",
    "The forecast service is unreachable", "This forecast cannot be shown", "This forecast cannot be shown",
  ]);
});

test("a quiet day's line names the highest chance and compares it with the flag threshold", async () => {
  // Like 2026-12-06's real forecast: East Boston on top at 1.5%, under the live threshold, which rounds to 9.6%.
  const quiet = await summaryOf(quietRows(REAL_THRESHOLD, {"East Boston": 0.0152}));
  assert.equal(headline(quiet), "0 of 24 neighborhoods flagged");
  assert.equal(resultLine(quiet), "East Boston has the highest chance, 1.5%, under the flag threshold of about 9.6%.");
  assert.ok(quiet.rows.every((row) => !row.flagged));
  // An exact threshold needs no "about".
  const exact = await summaryOf(quietRows(0.096, {"East Boston": 0.0152}));
  assert.equal(resultLine(exact), "East Boston has the highest chance, 1.5%, under the 9.6% flag threshold.");
  // A top chance printed by rule 2 meets the threshold at its own decimals, as the card's note does.
  const close = await summaryOf(quietRows(0.0964, {"Hyde Park": 0.0962}));
  assert.equal(resultLine(close), "Hyde Park has the highest chance, 9.62%, under the 9.64% flag threshold.");
  // Neighborhoods tied for the top share it; past three, they are counted.
  const tied = await summaryOf(quietRows(REAL_THRESHOLD, {"East Boston": 0.0152, "South Boston": 0.0152}));
  assert.equal(resultLine(tied),
    "East Boston and South Boston share the highest chance, 1.5%, under the flag threshold of about 9.6%.");
  const even = await summaryOf(quietRows(REAL_THRESHOLD));
  assert.equal(resultLine(even), "24 neighborhoods share the highest chance, 0.5%, under the flag threshold of about 9.6%.");
});

test("the link to the list says how many are flagged", async () => {
  assert.equal(flaggedLink(await summaryOf(FIXTURE)), "View all 3 flagged neighborhoods");
  assert.equal(flaggedLink(await summaryOf(rowsWith(0.096, {Roxbury: 0.01, Mattapan: 0.01}))), "View the flagged neighborhood");
  assert.equal(flaggedLink({flagged: 14}), "View all 14 flagged neighborhoods");
});

test("the result line names the flagged, highest chance first: all three, or three and how many more", async () => {
  const fixture = await summaryOf(FIXTURE);
  assert.equal(resultLine(fixture), "Dorchester, Roxbury and Mattapan");
  // A busy day: 14 of 24 flagged.
  const busy = await summaryOf(rowsWith(0.096, {
    Dorchester: 0.2873, Roxbury: 0.2521, Mattapan: 0.2210, "Hyde Park": 0.1984, "East Boston": 0.1792,
    "South Boston": 0.1655, "Jamaica Plain": 0.1530, Roslindale: 0.1418, "West Roxbury": 0.1297,
    Charlestown: 0.1183, Brighton: 0.1102, Allston: 0.1046, "South End": 0.0999, "Mission Hill": 0.0971,
    "Back Bay": 0.0712, Fenway: 0.0655, "North End": 0.0588, "Beacon Hill": 0.0533, "West End": 0.0497,
    Downtown: 0.0461, Chinatown: 0.0402, "South Boston Waterfront": 0.0377, Longwood: 0.0251,
    "Harbor Islands": 0.0089,
  }));
  assert.equal(headline(busy), "14 of 24 neighborhoods flagged");
  assert.equal(resultLine(busy), "Dorchester, Roxbury, Mattapan and 11 more");
  // Long names give way to fewer names, never to a second line.
  const long = await summaryOf(rowsWith(0.096, {
    Dorchester: 0.01, Roxbury: 0.01, Mattapan: 0.01, "South Boston Waterfront": 0.3, "West Roxbury": 0.25,
    "Jamaica Plain": 0.2, Charlestown: 0.15,
  }));
  assert.equal(resultLine(long), "South Boston Waterfront and 3 more");
  const one = await summaryOf(rowsWith(0.096, {Roxbury: 0.01, Mattapan: 0.01}));
  assert.equal(resultLine(one), "Dorchester");
});
