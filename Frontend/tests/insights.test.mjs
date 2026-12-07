// The page's views (#172, #239): which view a link opens, the hash each view writes, where the arrow keys,
// Home and End move the tabs, and Home's latest-forecast card. Then the Brief view's rules, on the contract's example brief
// (docs/contracts/fixtures/forecasts/2026-11-26.brief.json) and its forecast, with its plain words on made-up briefs
// too; the Model health view's, on the same brief; and History's, on the history contract's example
// (docs/contracts/fixtures/forecasts/history.json).

import assert from "node:assert/strict";
import {existsSync, readFileSync} from "node:fs";
import {test} from "node:test";

import {summarize} from "../forecast.mjs";
import {
  BRIEF_REASONS, EVENINGS, FEATURE_WORDS, FIRST_BRIEF, FIRST_LIVE, HEAT_LEGEND, HEAT_STEPS, HISTORY_PATH, PLAIN_ADVICE,
  RANGES, UNCLAIMED_TIP, VIEWS, briefCards, caughtText, briefCheck, briefFailure, briefHealth, briefMeta, briefMismatch, briefPath,
  briefProblem, briefSegments, claimRows, claimTip, dayTip, forecastCard, grouped, hashOf, healthDates, healthFailure,
  healthMeta, healthRows, heatStep, homeCard, heatmapView, historyFailure, historyMeta, historyProblem, historyUnits, inText,
  inputDays, inputText, inputTip, liveDates, loadBrief, loadHealthBriefs, loadHistory, plainBrief, plainHealth,
  rangeRows, rangeStart, rangeText, sourceOf, timesText, topDays, viewAfterKey, viewOf, xTicks, yTicks,
} from "../insights.mjs";

const REPO = new URL("../../", import.meta.url);
const read = (path) => readFileSync(new URL(path, REPO), "utf8");
const BRIEF = JSON.parse(read("docs/contracts/fixtures/forecasts/2026-11-26.brief.json"));
const FORECAST = summarize(JSON.parse(read("docs/contracts/fixtures/forecasts/2026-11-26.records.json")));
// The example brief's forecast date.
const BRIEF_DATE = BRIEF.forecast_date;
const MONITORING = "gs://boston-resilience-twin-data/monitoring/2026-12-03.json";
// A checkout from before the agent service (#215) has no Agents/config/, so nothing to compare the words with.
const BEFORE_AGENT = existsSync(new URL("Agents/config/", REPO)) ? false : "this checkout predates the agent service (#215)";
const copy = (value) => structuredClone(value);

// A CSV file as a list of objects keyed by its header, quoted fields and all.
function csv(text) {
  const rows = [];
  let row = [];
  let field = "";
  let quoted = false;
  for (let at = 0; at < text.length; at += 1) {
    const char = text[at];
    if (quoted && char === '"' && text[at + 1] === '"') {
      field += '"';
      at += 1;
    } else if (char === '"') {
      quoted = !quoted;
    } else if (!quoted && char === ",") {
      row.push(field);
      field = "";
    } else if (!quoted && char === "\n") {
      rows.push([...row, field.replace(/\r$/, "")]);
      row = [];
      field = "";
    } else {
      field += char;
    }
  }
  if (field || row.length > 0) rows.push([...row, field.replace(/\r$/, "")]);
  const [head, ...body] = rows;
  return body.map((cells) => Object.fromEntries(head.map((name, index) => [name, cells[index]])));
}

test("a hash names a view; anything else, or none, is Home, the first page", () => {
  assert.deepEqual(VIEWS, ["home", "map", "brief", "history", "health", "research"]);
  assert.deepEqual(["#map", "#brief", "#history", "#health", "#research", "#home", "brief"].map((hash) => viewOf(hash)),
    ["map", "brief", "history", "health", "research", "home", "brief"]);
  for (const other of ["", "#", "#Map", "#settings", null, undefined]) {
    assert.equal(viewOf(other), "home", String(other));
  }
});

test("a link with a date and no view opens the map, as every dated link did before Home; its hash still wins", () => {
  assert.equal(viewOf("", VIEWS, "?date=2026-12-07"), "map");
  assert.equal(viewOf("#settings", VIEWS, "?date=2026-12-07"), "map");
  assert.equal(viewOf("#brief", VIEWS, "?date=2026-12-07"), "brief");
  assert.equal(viewOf("#home", VIEWS, "?date=2026-12-07"), "home");
  assert.equal(viewOf("", VIEWS, "?day=2026-12-07"), "home");
});

test("Home writes no hash on a bare link and #home on a dated one; every other view its own; each reads back", () => {
  assert.deepEqual(VIEWS.map((view) => hashOf(view)), ["", "#map", "#brief", "#history", "#health", "#research"]);
  assert.deepEqual(VIEWS.map((view) => hashOf(view, "?date=2026-12-07")),
    ["#home", "#map", "#brief", "#history", "#health", "#research"]);
  for (const search of ["", "?date=2026-12-07"]) {
    for (const view of VIEWS) assert.equal(viewOf(hashOf(view, search), VIEWS, search), view, `${view} ${search}`);
  }
});

test("arrow keys move between tabs and wrap at the ends; Home and End jump; other keys do nothing", () => {
  assert.equal(viewAfterKey("home", "ArrowRight"), "map");
  assert.equal(viewAfterKey("map", "ArrowRight"), "brief");
  assert.equal(viewAfterKey("health", "ArrowRight"), "research");
  assert.equal(viewAfterKey("research", "ArrowRight"), "home");
  assert.equal(viewAfterKey("home", "ArrowLeft"), "research");
  assert.equal(viewAfterKey("map", "ArrowLeft"), "home");
  assert.equal(viewAfterKey("history", "ArrowLeft"), "brief");
  assert.equal(viewAfterKey("history", "Home"), "home");
  assert.equal(viewAfterKey("brief", "End"), "research");
  assert.equal(viewAfterKey("brief", "Enter"), null);
  assert.equal(viewAfterKey("brief", "ArrowDown"), null);
});

test("only the views whose pages are built: a link to another opens Home, or the map without Home", () => {
  assert.equal(viewOf("#brief", ["home", "map"]), "home");
  assert.equal(viewOf("#brief", ["map"]), "map");
  assert.equal(viewOf("", ["map"]), "map");
  assert.equal(viewOf("#brief", ["map", "brief"]), "brief");
  assert.equal(viewOf("#history", ["map", "brief"]), "map");
  assert.equal(viewAfterKey("map", "ArrowRight", ["map", "brief"]), "brief");
  assert.equal(viewAfterKey("brief", "ArrowRight", ["map", "brief"]), "map");
  assert.equal(viewAfterKey("map", "ArrowLeft", ["map", "brief", "health"]), "health");
  assert.equal(viewAfterKey("map", "End", ["map", "brief", "health"]), "health");
  assert.equal(viewAfterKey("map", "ArrowRight", ["map"]), "map");
});

test("the inputs a brief can name are the agent's, with its kinds and words, and the catalog's days", {skip: BEFORE_AGENT}, () => {
  const labels = csv(read("Agents/config/feature_labels.csv"));
  assert.deepEqual(Object.keys(FEATURE_WORDS), labels.map((row) => row.feature));
  for (const {feature, kind, label} of labels) {
    assert.equal(FEATURE_WORDS[feature].kind, kind, feature);
    assert.equal(FEATURE_WORDS[feature].label, label, feature);
  }
  const catalog = new Map(csv(read("Data-Pipeline/config/feature_catalog.csv")).map((row) => [row.feature, row]));
  for (const [feature, {kind, from, to}] of Object.entries(FEATURE_WORDS)) {
    assert.equal(catalog.get(feature)?.use_in_model, "yes", feature);
    if (kind !== "ratio") {
      assert.deepEqual([from, to], [0, 0], feature);
      continue;
    }
    const [, first, last] = catalog.get(feature).note.match(/for days D-([0-9]+)(?: to D-([0-9]+))?/);
    assert.deepEqual([from, to], [-Number(first), -Number(last ?? first)], feature);
  }
});

test("an input shows the text's number with its unit, and the days it covers", () => {
  assert.equal(inputText("tree_rel7", "2.4", 2.37), "2.4× usual");
  assert.equal(inputText("alert_tree_count", "1", 1), "1 alert");
  assert.equal(inputText("alert_snow_ice_count", "3", 3), "3 alerts");
  assert.equal(inputText("wx_precip_mm", "4.2", 4.2), "4.2 mm (0.17 in)");
  assert.equal(inputText("wx_gust_max_ms", "14.8", 14.8), "14.8 m/s (33 mph)");
  assert.equal(inputText("static_density", "12000.5", 12000.5), "12000.5");
  assert.equal(inputDays("tree_rel_last", "2026-11-26"), "Nov 24");
  assert.equal(inputDays("tree_rel7", "2026-11-26"), "Nov 18 to Nov 24");
  assert.equal(inputDays("snow_ice_rel28", "2026-03-01"), "Jan 31 to Feb 27");
  assert.equal(inputDays("wx_gust_max_ms", "2026-11-26"), "Nov 26");
  assert.equal(inputDays("static_density", "2026-11-26"), "");
  assert.deepEqual(inputTip("tree_rel7", "2026-11-26"), [
    {text: "Tree requests, past week", strong: true},
    {text: "Tree requests over the week up to yesterday as a multiple of the neighborhood's usual level."},
    {text: "Nov 18 to Nov 24"},
  ]);
  assert.deepEqual(inputTip("static_density", "2026-11-26"), [{text: "static_density", strong: true}]);
});

test("a display is in the text only as a whole number, as the critic's rule 3 reads it", () => {
  assert.ok(inText("probability 0.14.", "0.14"));
  assert.ok(inText("alert_tree_count is 1.", "1"));
  assert.ok(inText("threshold of 0.096: Dorchester", "0.096"));
  assert.ok(!inText("probability 0.14", "0.1"));
  assert.ok(!inText("gusts of 14.8", "1"));
  assert.ok(!inText("gusts of 14.8", "4.8"));
  assert.ok(!inText("tree_rel7 is high", "7"));
  assert.ok(!inText("version 0.10.5", "0.10"));
  assert.ok(!inText("café5", "5"));
});

test("the example's text: every number is a claim, and each column name an input", () => {
  const segments = briefSegments(BRIEF.text, BRIEF.claims);
  assert.equal(segments.map((segment) => segment.text).join(""), BRIEF.text);
  assert.deepEqual(segments.filter((segment) => segment.kind === "claim").map((segment) => segment.ids.join(" ")),
    ["c1", "c2", "c5", "c8", "c3", "c4", "c6", "c7", "c9", "c10"]);
  assert.deepEqual(segments.filter((segment) => segment.kind === "term").map((segment) => segment.feature),
    ["tree_rel7", "wx_gust_max_ms", "tree_rel_last", "wx_precip_mm", "tree_rel28", "alert_tree_count"]);
  assert.equal(segments.filter((segment) => segment.kind === "unclaimed").length, 0);
});

test("one number can stand for several claims; a number no claim shows has no source", () => {
  const text = "Rain of 4.2 mm in Roxbury and Mattapan on November 26; 0.14 is not 0.1, nor 14.8 a 1; snake_case stays.";
  const claims = [{id: "c1", display: "4.2"}, {id: "c2", display: "4.2"}, {id: "c3", display: "0.1"}, {id: "c4", display: "1"}];
  const segments = briefSegments(text, claims);
  assert.equal(segments.map((segment) => segment.text).join(""), text);
  assert.deepEqual(segments.filter((segment) => segment.kind !== "text").map(({kind, text: shown, ids}) =>
    [kind, shown, ids?.join(" ")]), [
    ["claim", "4.2", "c1 c2"], ["unclaimed", "26", undefined], ["unclaimed", "0.14", undefined],
    ["claim", "0.1", "c3"], ["unclaimed", "14.8", undefined], ["claim", "1", "c4"],
  ]);
});

test("a claim's source is one of the three allowed files, or not allowed", () => {
  assert.deepEqual(sourceOf("gs://boston-resilience-twin-data/forecasts/2026-11-26.parquet"),
    {kind: "forecast", label: "Forecast file", path: "forecasts/2026-11-26.parquet"});
  assert.deepEqual(sourceOf("gs://boston-resilience-twin-data/dvc/files/md5/9c/2e5a1d7b3f48e6a0d4c8b2f1e97a35"),
    {kind: "inputs", label: "Forecast inputs file", path: "dvc/files/md5/9c/2e5a1d7b3f48e6a0d4c8b2f1e97a35"});
  assert.deepEqual(sourceOf(MONITORING), {kind: "monitoring", label: "Monitoring file", path: "monitoring/2026-12-03.json"});
  for (const file of ["forecasts/2026-11-26.parquet", "gs://another-bucket/forecasts/2026-11-26.parquet",
    "gs://boston-resilience-twin-data/processed/features.parquet"]) {
    assert.equal(sourceOf(file).kind, "other", file);
    assert.equal(sourceOf(file).label, "Not an allowed file", file);
  }
});

test("the example's claims, in words, each with its exact value and source, and each in the text", () => {
  const rows = claimRows(BRIEF);
  assert.deepEqual(rows.map((row) => row.id), BRIEF.claims.map((claim) => claim.id));
  assert.ok(rows.every((row) => row.inText));
  assert.deepEqual(rows.map((row) => row.what), [
    "Flag threshold", "Dorchester · Chance of a surge", "Dorchester · Tree requests, past week",
    "Dorchester · Strongest gust tomorrow", "Roxbury · Chance of a surge", "Roxbury · Tree requests yesterday",
    "Roxbury · Precipitation tomorrow", "Mattapan · Chance of a surge", "Mattapan · Tree requests, past 4 weeks",
    "Mattapan · Wind and storm alerts tomorrow",
  ]);
  assert.deepEqual(rows[1], {
    id: "c2", display: "0.19", value: "0.1873", what: "Dorchester · Chance of a surge", kind: "forecast",
    source: "Forecast file", path: "forecasts/2026-11-26.parquet", field: "probability", inText: true,
  });
  assert.deepEqual(rows[7].display, "0.10");
  assert.deepEqual(rows[7].value, "0.096");
  const health = claimRows({text: "F1 0.62, gap 0.31, recall 0.5", claims: [
    {id: "c1", value: 0.6231, display: "0.62", source: {file: MONITORING, field: "windows.30d.f1.value", row: null}},
    {id: "c2", value: 0.3125, display: "0.31", source: {file: MONITORING, field: "fairness.gap.value", row: null}},
    {id: "c3", value: 0.5, display: "0.50", source: {file: MONITORING, field: "windows.7d.recall.value", row: null}},
  ]});
  assert.deepEqual(health.map((row) => [row.what, row.inText]),
    [["F1 score, last 30 days", true], ["Fairness gap, last 30 days", true], ["Surges caught (recall), last 7 days", false]]);
  const [other] = claimRows({text: "0.5", claims: [
    {id: "c1", value: 0.5, display: "0.5", source: {file: "gs://boston-resilience-twin-data/processed/features.parquet",
      field: "tree_rel7", row: {unit: "Allston", date: "2026-11-26"}}},
  ]});
  assert.deepEqual([other.kind, other.source, other.what], ["other", "Not an allowed file", "tree_rel7"]);
});

test("a number's hover says what it is, its exact value and where it comes from", () => {
  const rows = claimRows(BRIEF);
  assert.deepEqual(claimTip([rows[1]]), [
    {text: "Dorchester · Chance of a surge", strong: true}, {text: "Exact value 0.1873"},
    {text: "Forecast file: probability"},
  ]);
  const four = claimTip([rows[1], rows[4], rows[7], rows[0]]);
  assert.deepEqual(four.map((line) => line.text), [
    "Dorchester · Chance of a surge", "Roxbury · Chance of a surge", "Mattapan · Chance of a surge", "and 1 more",
    "Exact values 0.1873, 0.1421, 0.096", "Forecast file: probability", "Forecast file: threshold",
  ]);
  assert.equal(UNCLAIMED_TIP[0].text, "No source");
});

test("the check over the table: the example passes; a claim not in the text and an unsourced number do not", () => {
  const rows = claimRows(BRIEF);
  assert.deepEqual(briefCheck(rows, briefSegments(BRIEF.text, BRIEF.claims)),
    {ok: true, lines: ["Every number in the text has a source, and every claim is in the text."]});
  const brief = copy(BRIEF);
  brief.text = brief.text.replace("probability 0.19", "probability 0.187").replace("is 14.8", "is 14.8 on 26 and 27");
  const check = briefCheck(claimRows(brief), briefSegments(brief.text, brief.claims));
  assert.deepEqual(check, {ok: false, lines: [
    "Claim c2 is not in the text.", "The numbers 0.187, 26, 27 in the text have no source.",
  ]});
});

test("a brief that breaks the contract is not shown, and says why", () => {
  assert.equal(briefProblem(BRIEF, BRIEF_DATE), "");
  const broken = (change) => {
    const brief = copy(BRIEF);
    change(brief);
    return briefProblem(brief, BRIEF_DATE);
  };
  assert.equal(briefProblem([], BRIEF_DATE), "the answer is not an object");
  assert.equal(briefProblem(BRIEF, "2026-11-27"), 'the brief is for "2026-11-26", not 2026-11-27');
  assert.equal(broken((brief) => { brief.contract = "brief/v2"; }), 'the contract is "brief/v2", not brief/v1');
  assert.equal(broken((brief) => { brief.text = " "; }), "the text is missing");
  assert.equal(broken((brief) => { brief.claims = {}; }), "flagged or claims is not a list");
  assert.equal(broken((brief) => { brief.model_health.f1 = {value: 0.5, reason: "no data"}; }),
    "model_health is not the three metrics");
  assert.equal(broken((brief) => { delete brief.model_health.fairness_gap; }), "model_health is not the three metrics");
  assert.equal(broken((brief) => { brief.claims[1].value = "0.1873"; }), "a claim is not an id, a value, a display and a source");
  assert.equal(broken((brief) => { brief.claims[1].id = "c1"; }), "claim c1 appears twice");
  assert.equal(broken((brief) => { brief.flagged[0].probability = null; }),
    "a flagged neighborhood is not a unit, a probability and its inputs");
  assert.equal(broken((brief) => { brief.flagged[1].associations[0] = null; }), "Roxbury: an input is not a name and a number");
  assert.equal(broken((brief) => { brief.flagged[0].associations[0].value = 2.4; }), "Dorchester: tree_rel7 has no claim");
  assert.equal(broken((brief) => { brief.claims[2].source.row.unit = "Roxbury"; }), "Dorchester: tree_rel7 has no claim");
});

test("the brief's line names its forecast date, model and data", () => {
  assert.equal(briefMeta(BRIEF),
    "Forecast for Thursday, November 26, 2026, written the evening before · Model version 1 · Data 7ea796239d55");
});

test("a brief written for another run of the forecast says so", () => {
  assert.equal(briefMismatch(BRIEF, FORECAST), "");
  assert.equal(briefMismatch(BRIEF, {...FORECAST, modelVersion: "2", dataVersion: `sha256:${"ab".repeat(32)}`}),
    "This brief was written for another run of this forecast: model version 1, not 2; data 7ea796239d55, not "
    + "abababababab. Its numbers may not match the map.");
  const rows = FORECAST.rows.map((row) => (row.unit === "Mattapan" ? {...row, probability: 0.0961} : row));
  assert.match(briefMismatch(BRIEF, {...FORECAST, rows}), /: other flagged neighborhoods or chances\./);
  const fewer = FORECAST.rows.map((row) => (row.unit === "Mattapan" ? {...row, flagged: false} : row));
  assert.match(briefMismatch(BRIEF, {...FORECAST, rows: fewer}), /: other flagged neighborhoods or chances\./);
});

test("each flagged neighborhood's card: the chance as the map prints it, and the inputs with their units", () => {
  const cards = briefCards(BRIEF, FORECAST);
  assert.deepEqual(cards.map(({unit, text, inputs}) => [unit, text, inputs.map(({words, value}) => `${words}: ${value}`)]), [
    ["Dorchester", "18.7%", ["Tree requests, past week: 2.4× usual", "Strongest gust tomorrow: 14.8 m/s (33 mph)"]],
    ["Roxbury", "14.2%", ["Tree requests yesterday: 1.9× usual", "Precipitation tomorrow: 4.2 mm (0.17 in)"]],
    ["Mattapan", "9.6%", ["Tree requests, past 4 weeks: 1.6× usual", "Wind and storm alerts tomorrow: 1 alert"]],
  ]);
  const map = new Map(FORECAST.rows.map((row) => [row.unit, row.share]));
  for (const card of cards) assert.equal(card.share, map.get(card.unit), card.unit);
  const quiet = {...BRIEF, flagged: []};
  assert.deepEqual(briefCards(quiet, FORECAST), []);
});

test("model health the brief copied: the text's numbers, or why there are none, said once when shared", () => {
  const example = briefHealth(BRIEF);
  assert.deepEqual(example.rows.map((row) => [row.title, row.value, row.reason, row.measured]), [
    ["F1 score", "Not measured yet", "", false], ["Surges caught", "Not measured yet", "", false],
    ["Fairness gap", "Not measured yet", "", false],
  ]);
  assert.equal(example.shared, "No forecast has been graded yet");
  const graded = {
    model_health: {
      f1: {value: 0.6231, reason: null}, recall: {value: null, reason: "insufficient data"},
      fairness_gap: {value: 0.1278, reason: null},
    },
    claims: [{id: "c9", value: 0.6231, display: "0.62", source: {file: MONITORING, field: "windows.30d.f1.value", row: null}}],
  };
  const health = briefHealth(graded);
  assert.deepEqual(health.rows.map((row) => [row.value, row.reason, row.measured]), [
    ["0.62", "", true], ["Not measured yet", BRIEF_REASONS["insufficient data"], false], ["0.13", "", true],
  ]);
  assert.equal(health.shared, "");
  const mixed = briefHealth({...graded, model_health: {
    f1: {value: null, reason: "undefined"}, recall: {value: null, reason: "insufficient data"},
    fairness_gap: {value: null, reason: "insufficient data"},
  }});
  assert.deepEqual(mixed.rows.map((row) => row.reason), [
    "Not defined for the forecasts graded so far", "Too few graded surges so far", "Too few graded surges so far",
  ]);
  assert.equal(mixed.shared, "");
});

// A made-up brief for the example's date: flags of [unit, probability, {input: value}], each input with its claim,
// shown at one decimal as the agent shows a ratio.
const INPUTS_FILE = "gs://boston-resilience-twin-data/dvc/files/md5/9c/2e5a1d7b3f48e6a0d4c8b2f1e97a35";
function madeUp(flags, model_health = BRIEF.model_health) {
  const flagged = flags.map(([unit, probability, inputs = {}]) => ({
    unit, probability, associations: Object.entries(inputs).map(([feature, value]) => ({feature, value})),
  }));
  const claims = flagged.flatMap((flag) => flag.associations.map(({feature, value}, index) => ({
    id: `${flag.unit}-${index}`, value, display: value.toFixed(1),
    source: {file: INPUTS_FILE, field: feature, row: {unit: flag.unit, date: BRIEF_DATE}},
  })));
  return {...BRIEF, flagged, claims, model_health};
}
const SURGE = "far more 311 requests about snow and ice, or about trees, than usual for the time of year";

test("in plain words, the example brief: the flags and their day, the chances, what goes with them, the model", () => {
  const lines = plainBrief(BRIEF, FORECAST);
  assert.deepEqual(lines, [
    {lead: "3 of Boston's 24 neighborhoods are flagged for Thursday, November 26.", text: `They may get ${SURGE}.`},
    {lead: "Chance of a surge:", text: "Dorchester (18.7%), Roxbury (14.2%) and Mattapan (9.6%). A neighborhood is "
      + "flagged once its chance reaches 9.6%."},
    {lead: "What goes with these flags:", text: "a wind or storm alert from the National Weather Service, 0.17 inches "
      + "of precipitation (rain or snow) and gusts up to 33 mph. Tree requests have been above usual lately in "
      + "Dorchester, Roxbury and Mattapan."},
    {lead: "How the model is doing:", text: "Not known yet, as no forecast has been graded so far."},
    {lead: "Keep in mind:", text: PLAIN_ADVICE},
  ]);
  assert.match(PLAIN_ADVICE, /^this is advice, not a warning, and a person reviews every recommendation\. /);
  // No term a reader would need to look up, no column name, no cause and no dash.
  const words = lines.map(({lead, text}) => `${lead} ${text}`).join(" ");
  assert.doesNotMatch(words, /\bF1\b|recall|precision|threshold|probability|_rel|_count|_mm\b|because|storm surge|\u2014/i);
});

test("in plain words, one flag names it, and more than three give the highest three and the rest's count", () => {
  const one = plainBrief(madeUp([["Dorchester", 0.1873]]), FORECAST);
  assert.deepEqual(one.slice(0, 3), [
    {lead: "1 of Boston's 24 neighborhoods is flagged for Thursday, November 26.", text: `Dorchester may get ${SURGE}.`},
    {lead: "Chance of a surge:", text: "Dorchester (18.7%). A neighborhood is flagged once its chance reaches 9.6%."},
    {lead: "What goes with this flag:", text: "the brief names none."},
  ]);
  const four = plainBrief(madeUp([["Dorchester", 0.4], ["Roxbury", 0.3], ["Mattapan", 0.2], ["Hyde Park", 0.1]]),
    FORECAST);
  assert.equal(four[1].text, "highest in Dorchester (40.0%), Roxbury (30.0%) and Mattapan (20.0%); the other one is in "
    + "the cards below. A neighborhood is flagged once its chance reaches 9.6%.");
  // A threshold that one decimal rounds is "about" it; the flags are listed most likely first, whatever their order.
  const units = ["Allston", "Back Bay", "Brighton", "Charlestown", "Chinatown", "Dorchester"];
  const six = madeUp(units.map((unit, index) => [unit, 0.1 + index / 100, {tree_rel7: 2}]));
  const lines = plainBrief(six, {...FORECAST, threshold: 0.0959946834206164});
  assert.equal(lines[1].text, "highest in Dorchester (15.0%), Chinatown (14.0%) and Charlestown (13.0%); the other 3 "
    + "are in the cards below. A neighborhood is flagged once its chance reaches about 9.6%.");
  assert.equal(lines[2].text, "Tree requests have been above usual lately in Dorchester, Chinatown, Charlestown, "
    + "Brighton and 2 more.");
});

test("in plain words, what goes with the flags: each alert kind, amounts in inches, the gust in mph, ratios over 1.0", () => {
  const brief = madeUp([
    ["Dorchester", 0.5, {tree_rel3: 1.5, alert_tree_count: 1, wx_precip_mm: 25.4, wx_gust_max_ms: 20}],
    ["Roxbury", 0.4, {snow_ice_rel7: 2, alert_tree_count: 2, wx_precip_mm: 12.7, wx_snowfall_mm: 50.8}],
    ["Mattapan", 0.3, {tree_rel7: 1.04, alert_flooding_count: 1, alert_snow_ice_count: 3}],
    ["Hyde Park", 0.2, {tree_rel_last: 1.2, alert_snow_ice_count: 3}],
  ]);
  assert.equal(plainBrief(brief, FORECAST)[2].text, "3 winter storm alerts, up to 2 wind or storm alerts and a flood "
    + "alert from the National Weather Service, up to 1.00 inches of precipitation (rain or snow), 2.00 inches of snow "
    + "and gusts up to 45 mph. Snow and ice requests have been above usual lately in Roxbury. Tree requests have been "
    + "above usual lately in Dorchester and Hyde Park.");
  // Mattapan's 1.04 shows as 1.0, the usual level, so it is left out, as the agent leaves it out.
  const ratiosOnly = madeUp([["Mattapan", 0.3, {tree_rel7: 1.04}], ["Hyde Park", 0.2, {tree_rel28: 1.3}]]);
  assert.equal(plainBrief(ratiosOnly, FORECAST)[2].text, "Tree requests have been above usual lately in Hyde Park.");
  assert.equal(plainBrief(madeUp([["Mattapan", 0.3, {tree_rel7: 1.04}]]), FORECAST)[2].text, "the brief names none.");
});

test("in plain words, a quiet day gives the highest chance and where, and says what a flag would mean", () => {
  const records = JSON.parse(read("docs/contracts/fixtures/forecasts/2026-11-26.records.json"));
  const quiet = (change) => summarize(records.map((row) => ({
    ...row, prediction: 0, probability: row.probability / 10, ...change(row),
  })));
  const brief = madeUp([]);
  const lines = plainBrief(brief, quiet(() => ({})));
  assert.deepEqual(lines.slice(0, 2), [
    {lead: "No neighborhood is flagged for Thursday, November 26.",
      text: `A flag would mean a neighborhood may get ${SURGE}.`},
    {lead: "Chance of a surge:", text: "the highest is 1.9%, in Dorchester. A neighborhood is flagged once its chance "
      + "reaches 9.6%."},
  ]);
  assert.deepEqual(lines.slice(2).map(({lead}) => lead), ["How the model is doing:", "Keep in mind:"]);
  const tied = (names) => quiet((row) => (names.includes(row.unit) ? {probability: 0.02} : {}));
  assert.match(plainBrief(brief, tied(["Dorchester", "Roxbury"]))[1].text,
    /^the highest is 2\.0%, in Dorchester and Roxbury\./);
  assert.match(plainBrief(brief, tied(["Allston", "Back Bay", "Dorchester", "Roxbury"]))[1].text,
    /^the highest is 2\.0%, in 4 neighborhoods\./);
});

test("in plain words, the model's health: surges caught out of 10, the score out of 1, the gap, or why not yet", () => {
  const health = (f1, recall, gap) => ({f1, recall, fairness_gap: gap});
  const none = (reason) => ({value: null, reason});
  const value = (number) => ({value: number, reason: null});
  const brief = (model_health, claims = []) => ({model_health, claims});
  assert.equal(plainHealth(BRIEF), "Not known yet, as no forecast has been graded so far.");
  const shared = (reason) => plainHealth(brief(health(none(reason), none(reason), none(reason))));
  assert.equal(shared("insufficient data"), "Not known yet, as too few surges have been graded so far.");
  assert.equal(shared("undefined"), "Not known yet, as the forecasts graded so far cannot give a number.");
  assert.equal(shared("a new reason"), "Not known yet, as a new reason.");
  const f1Claim = {id: "c9", value: 0.6231, display: "0.62", source: {file: MONITORING, field: "windows.30d.f1.value"}};
  assert.equal(plainHealth(brief(health(value(0.6231), value(0.7143), value(0.1278)), [f1Claim])),
    "Over the last 30 days it caught about 7 in 10 surges. Counting surges caught and false alarms together, it "
    + "scores 0.62 out of 1, where 1 means every surge caught with no false alarm. The share of surges it caught "
    + "differs by 0.13 between higher- and lower-poverty neighborhoods, where 0 means no difference.");
  assert.equal(plainHealth(brief(health(value(0.5), value(0.6), none("insufficient data")))),
    "Over the last 30 days it caught about 6 in 10 surges. Counting surges caught and false alarms together, it "
    + "scores 0.50 out of 1, where 1 means every surge caught with no false alarm. Whether it catches surges as often "
    + "in higher-poverty neighborhoods as in lower-poverty ones is not known yet, as too few surges have been graded "
    + "so far.");
  assert.equal(plainHealth(brief(health(none("undefined"), none("insufficient data"), value(0)))),
    "How many surges it catches is not known yet, as too few surges have been graded so far. Its overall score, "
    + "counting surges caught and false alarms together, is not known yet, as the forecasts graded so far cannot give "
    + "a number. The share of surges it caught differs by 0.00 between higher- and lower-poverty neighborhoods, where "
    + "0 means no difference.");
  assert.deepEqual([0, 0.04, 0.05, 0.5, 0.7143, 0.94, 0.96, 1].map(caughtText), [
    "none of the surges", "fewer than 1 in 10 surges", "about 1 in 10 surges", "about 5 in 10 surges",
    "about 7 in 10 surges", "about 9 in 10 surges", "nearly every surge", "every surge",
  ]);
});

test("a brief loads from brt-web's route for its date, or says why not", async () => {
  assert.equal(briefPath(BRIEF_DATE), "briefs/2026-11-26");
  const answer = (status, body) => async (path) => {
    assert.equal(path, briefPath(BRIEF_DATE));
    return new Response(typeof body === "string" ? body : JSON.stringify(body), {status});
  };
  assert.deepEqual(await loadBrief(BRIEF_DATE, {fetchImpl: answer(200, BRIEF)}), {ok: true, brief: BRIEF});
  assert.deepEqual(await loadBrief(BRIEF_DATE, {fetchImpl: answer(404, {detail: "Not Found"})}),
    {ok: false, kind: "missing", detail: ""});
  assert.deepEqual(await loadBrief(BRIEF_DATE, {fetchImpl: answer(503, "")}),
    {ok: false, kind: "server", detail: "error 503"});
  assert.deepEqual(await loadBrief(BRIEF_DATE, {fetchImpl: answer(200, "{not json")}),
    {ok: false, kind: "malformed", detail: "the answer is not JSON"});
  assert.deepEqual(await loadBrief(BRIEF_DATE, {fetchImpl: answer(200, {...BRIEF, contract: "brief/v0"})}),
    {ok: false, kind: "malformed", detail: 'the contract is "brief/v0", not brief/v1'});
  const offline = async () => {
    throw new TypeError("Failed to fetch");
  };
  assert.deepEqual(await loadBrief(BRIEF_DATE, {fetchImpl: offline}), {ok: false, kind: "network", detail: ""});
});

test("a date's brief that cannot be shown gets a title and a reason", () => {
  assert.equal(FIRST_BRIEF, "2026-12-07");
  assert.deepEqual(briefFailure("missing", "2026-12-06"), {
    title: "No brief for Sunday, December 6, 2026",
    text: "The agent's briefs start with the forecast for Monday, December 7, 2026.",
  });
  assert.deepEqual(briefFailure("missing", "2026-12-08"), {
    title: "No brief for Tuesday, December 8, 2026",
    text: "The agent writes a brief after each evening's forecast. None is stored for this one yet: it may still be "
      + "on its way, or the critic did not pass it.",
  });
  assert.deepEqual(briefFailure("malformed", "2026-12-06", "the text is missing"),
    {title: "This brief cannot be shown", text: "The text is missing."});
  assert.deepEqual(briefFailure("server", "2026-12-06", "error 503"),
    {title: "The brief could not be loaded", text: "The service answered with error 503. Try again in a few minutes."});
  assert.deepEqual(briefFailure("network", "2026-12-06"),
    {title: "The brief could not be loaded", text: "The service could not be reached. Try again in a few minutes."});
});

// The Model health view's rules: the briefs of the last evenings, on the example brief.

test("the briefs to read: the last 30 evenings since the first brief, newest first", () => {
  assert.equal(EVENINGS, 30);
  // 3:35 PM on Dec 7 in Boston: tomorrow is Dec 8.
  assert.deepEqual(healthDates(new Date("2026-12-07T20:35:00Z")), ["2026-12-08", "2026-12-07"]);
  assert.deepEqual(healthDates(new Date("2026-12-05T17:00:00Z")), []);
  const spring = healthDates(new Date("2027-03-01T17:00:00Z"));
  assert.deepEqual([spring.length, spring[0], spring.at(-1)], [30, "2027-03-02", "2027-02-01"]);
});

test("the last evenings' briefs load together; a missing one is skipped, another failure counted", async () => {
  const site = (answers) => async (path) => {
    const [status, body] = answers[path] ?? [404, {detail: "Not Found"}];
    return new Response(typeof body === "string" ? body : JSON.stringify(body), {status});
  };
  const dates = ["2026-11-27", "2026-11-26"];
  assert.deepEqual(await loadHealthBriefs(dates, {fetchImpl: site({"briefs/2026-11-26": [200, BRIEF]})}),
    {ok: true, briefs: [BRIEF], failed: 0});
  assert.deepEqual(await loadHealthBriefs(dates, {fetchImpl: site({
    "briefs/2026-11-27": [503, ""], "briefs/2026-11-26": [200, BRIEF],
  })}), {ok: true, briefs: [BRIEF], failed: 1});
  assert.deepEqual(await loadHealthBriefs(dates, {fetchImpl: site({})}), {ok: false, kind: "missing", detail: ""});
  assert.deepEqual(await loadHealthBriefs([], {fetchImpl: site({})}), {ok: false, kind: "missing", detail: ""});
  assert.deepEqual(await loadHealthBriefs(dates, {fetchImpl: site({"briefs/2026-11-26": [200, {...BRIEF, contract: "x"}]})}),
    {ok: false, kind: "malformed", detail: 'the contract is "x", not brief/v1'});
  assert.deepEqual(await loadHealthBriefs(dates, {fetchImpl: site({
    "briefs/2026-11-27": [500, ""], "briefs/2026-11-26": [503, ""],
  })}), {ok: false, kind: "server", detail: "error 500"});
});

test("the view's line names the newest brief; each evening is a row with its numbers or why there are none", () => {
  assert.equal(healthMeta(BRIEF),
    "From the brief for Thursday, November 26, 2026 · Model version 1 · Data 7ea796239d55");
  assert.deepEqual(healthRows([BRIEF]), [{
    date: "2026-11-26", label: "Thu, Nov 26", href: "?date=2026-11-26#brief", model: "1",
    cells: [{text: "No check yet", measured: false}, {text: "No check yet", measured: false},
      {text: "No check yet", measured: false}],
  }]);
  const graded = {
    ...BRIEF, forecast_date: "2026-12-20", model_version: "2",
    model_health: {
      f1: {value: 0.6231, reason: null}, recall: {value: null, reason: "insufficient data"},
      fairness_gap: {value: 0.1278, reason: null},
    },
    claims: [...BRIEF.claims,
      {id: "c11", value: 0.6231, display: "0.62", source: {file: MONITORING, field: "windows.30d.f1.value", row: null}}],
  };
  const [row] = healthRows([graded]);
  assert.deepEqual([row.label, row.href, row.model], ["Sun, Dec 20", "?date=2026-12-20#brief", "2"]);
  assert.deepEqual(row.cells, [{text: "0.62", measured: true}, {text: "Too few surges", measured: false},
    {text: "0.13", measured: true}]);
  const other = {...graded, model_health: {...graded.model_health, f1: {value: null, reason: "undefined"},
    fairness_gap: {value: null, reason: "something new"}}};
  assert.deepEqual(healthRows([other])[0].cells.map((cell) => cell.text), ["Not defined", "Too few surges",
    "something new"]);
});

test("no brief to show says why, and what to try", () => {
  assert.deepEqual(healthFailure("missing"), {title: "No model health to show yet",
    text: "The model's numbers come with each evening's brief, and none of the last evenings has one stored yet. "
      + "The agent writes a brief after each evening's forecast."});
  assert.deepEqual(healthFailure("malformed", "the text is missing"),
    {title: "The model health cannot be shown", text: "The text is missing."});
  assert.deepEqual(healthFailure("server", "error 503"), {title: "The model health could not be loaded",
    text: "The service answered with error 503. Try again in a few minutes."});
  assert.equal(healthFailure("network").text, "The service could not be reached. Try again in a few minutes.");
});

// History's rules, on the history contract's example (seven days of one year) and on a made-up history of four days
// across a new year in the same shape: two neighborhoods, A and B.
const FIXTURE_HISTORY = JSON.parse(read("docs/contracts/fixtures/forecasts/history.json"));
const HISTORY = {
  contract: "history/v1",
  as_of: "2026-01-05",
  data_version: `sha256:${"ab".repeat(32)}`,
  rule_id: "sd_k2_m5",
  first: "2025-12-30",
  last: "2026-01-02",
  columns: ["date", "requests", "usual", "surge_units"],
  days: [["2025-12-30", 3, 2.5, 0], ["2025-12-31", 40, 2.6, 2], ["2026-01-01", 12, 2.4, 1], ["2026-01-02", 5, 2.2, 1]],
  years: [2025, 2026],
  surge_days: [{unit: "A", by_year: [1, 2]}, {unit: "B", by_year: [1, 0]}],
};

test("a history file that cannot be trusted is not shown, and says why", () => {
  assert.equal(historyProblem(FIXTURE_HISTORY), "");
  assert.equal(historyProblem(HISTORY), "");
  assert.equal(historyUnits(FIXTURE_HISTORY).length, 24);
  assert.deepEqual(historyUnits(HISTORY), ["A", "B"]);
  const broken = (change) => {
    const doc = copy(HISTORY);
    change(doc);
    return historyProblem(doc);
  };
  assert.equal(historyProblem([]), "the answer is not an object");
  assert.equal(broken((doc) => { doc.contract = "history/v2"; }), 'the contract is "history/v2", not history/v1');
  assert.equal(broken((doc) => { doc.as_of = "2026-02-30"; }), "as_of or data_version is missing");
  assert.equal(broken((doc) => { delete doc.data_version; }), "as_of or data_version is missing");
  assert.equal(broken((doc) => { doc.surge_days = []; }), "the neighborhoods are missing");
  assert.equal(broken((doc) => { doc.surge_days[0] = {by_year: [1, 2]}; }), "the neighborhoods are missing");
  assert.equal(broken((doc) => { doc.columns = ["date", "requests"]; }),
    "the columns are not date, requests, usual and surge_units");
  assert.equal(broken((doc) => { doc.days[1][2] = -1; }), "a day is not [date, requests, usual, surge_units]");
  assert.equal(broken((doc) => { doc.days[1][3] = 3; }), "a day is not [date, requests, usual, surge_units]");
  assert.equal(broken((doc) => { doc.days = []; }), "a day is not [date, requests, usual, surge_units]");
  assert.equal(broken((doc) => { doc.days.splice(1, 1); }), "the days are not one a day, in order");
  assert.equal(broken((doc) => { doc.first = "2025-12-29"; }), "first and last are not the first and last days");
  assert.equal(broken((doc) => { doc.years = [2026]; }), "the years are not the days' years");
  assert.equal(broken((doc) => { doc.surge_days[1].by_year = [1]; }),
    "the surge days are not one count a year for each neighborhood");
  assert.equal(broken((doc) => { doc.surge_days[1].by_year = [1, 1]; }),
    "the surge days a year do not add up to the days'");
});

test("the history loads from brt-web's /history, or says why not", async () => {
  assert.equal(HISTORY_PATH, "history");
  const answer = (status, body) => async (path) => {
    assert.equal(path, HISTORY_PATH);
    return new Response(JSON.stringify(body), {status});
  };
  assert.deepEqual(await loadHistory({fetchImpl: answer(200, FIXTURE_HISTORY)}), {ok: true, history: FIXTURE_HISTORY});
  assert.deepEqual(await loadHistory({fetchImpl: answer(404, {})}), {ok: false, kind: "missing", detail: ""});
  assert.deepEqual(await loadHistory({fetchImpl: answer(200, {...HISTORY, years: []})}),
    {ok: false, kind: "malformed", detail: "the years are not the days' years"});
  assert.deepEqual(historyFailure("missing"), {title: "No history to show yet",
    text: "The evening run writes the history from its final labels each evening. It appears here after the next one."});
  assert.deepEqual(historyFailure("malformed", "the years are not the days' years"),
    {title: "The history cannot be shown", text: "The years are not the days' years."});
  assert.equal(historyFailure("server", "error 500").text, "The service answered with error 500. Try again in a few minutes.");
  assert.equal(historyFailure("network").title, "The history could not be loaded");
  assert.equal(historyMeta(FIXTURE_HISTORY),
    "From Nov 16, 2026 to Nov 22, 2026 · Updated the evening of Nov 25, 2026 · Data 7ea796239d55");
});

test("a range starts the day after the same date 12 months or 5 years back, or at the first day", () => {
  const long = {first: "2016-01-06", last: "2026-10-25"};
  assert.deepEqual(RANGES.map(([range]) => rangeStart(long, range)), ["2025-10-26", "2021-10-26", "2016-01-06"]);
  assert.equal(rangeStart(HISTORY, "12m"), "2025-12-30");
  assert.deepEqual(rangeRows(HISTORY, "all"), HISTORY.days);
  assert.equal(rangeText(HISTORY.days), "Dec 30, 2025 to Jan 2, 2026");
});

test("the y axis has round ticks from 0 past the largest value; the x axis names months or years", () => {
  assert.deepEqual(yTicks(2577), [0, 1000, 2000, 3000]);
  assert.deepEqual(yTicks(116.4), [0, 50, 100, 150]);
  assert.deepEqual(yTicks(40), [0, 10, 20, 30, 40]);
  assert.deepEqual(yTicks(0), [0, 1]);
  assert.deepEqual(xTicks(HISTORY.days, "12m"), [{index: 2, label: "2026"}]);
  const spring = [["2026-01-31", 1, 1, 0], ["2026-02-01", 1, 1, 0], ["2026-03-01", 1, 1, 0]];
  assert.deepEqual(xTicks(spring, "12m").map((tick) => tick.label), ["Feb", "Mar"]);
  assert.deepEqual(xTicks(spring, "all"), []);
});

test("a day's hover card leads with the values; the biggest days rank by neighborhoods in surge", () => {
  assert.deepEqual(dayTip(HISTORY.days[1], 2), {date: "Wednesday, December 31, 2025", lines: [
    {key: "requests", value: "40", words: "storm requests"},
    {key: "usual", value: "3", words: "usual for the time of year"},
    {key: "surge", value: "2 of 2", words: "neighborhoods in surge"},
  ]});
  assert.equal(dayTip(["2026-01-05", 1, 0.4, 0], 24).lines[0].words, "storm request");
  assert.equal(grouped(2577), "2,577");
  assert.deepEqual([timesText(47.2), timesText(5), timesText(2.27)], ["47×", "5.0×", "2.3×"]);
  assert.deepEqual(topDays(HISTORY.days, 2).map(({date, surge, requests, times}) => [date, surge, requests, times]), [
    ["2025-12-31", "2 of 2", "40", "15×"],
    ["2026-01-01", "1 of 2", "12", "5.0×"],
    ["2026-01-02", "1 of 2", "5", "2.3×"],
  ]);
  assert.deepEqual(topDays(HISTORY.days, 2, 1).map((day) => day.label), ["Wed, Dec 31, 2025"]);
  assert.deepEqual(topDays([["2026-01-05", 9, 0, 1]], 2)[0].times, "");
});

test("the heatmap: surge days a year by neighborhood, in steps, with each row's total", () => {
  assert.deepEqual([0, 1, 4, 5, 9, 10, 19, 20, 29, 30, 40].map(heatStep), [0, 1, 1, 2, 2, 3, 3, 4, 4, 5, 5]);
  assert.equal(HEAT_LEGEND.length, HEAT_STEPS.length + 1);
  const view = heatmapView(HISTORY);
  assert.deepEqual(view.years, ["2025", "2026"]);
  assert.deepEqual(view.rows.map(({unit, total, cells}) => [unit, total, cells.map((cell) => `${cell.value}:${cell.step}`)]),
    [["A", 3, ["1:1", "2:1"]], ["B", 1, ["1:1", "0:0"]]]);
  assert.equal(view.note, "2025 from Dec 30; 2026 to Jan 2.");
  const fixture = heatmapView(FIXTURE_HISTORY);
  assert.deepEqual(fixture.rows.filter((row) => row.total > 0).map(({unit, total}) => `${unit} ${total}`), [
    "Allston 1", "Back Bay 1", "Brighton 2", "Dorchester 2", "Jamaica Plain 1", "Roxbury 1", "West Roxbury 2",
  ]);
  assert.equal(fixture.note, "2026 from Nov 16 to Nov 22.");
});

test("the evening forecasts so far: the last 30 evenings since the first published one, newest first", () => {
  assert.equal(FIRST_LIVE, "2026-12-05");
  // 11 PM on Dec 5 in Boston: tomorrow is Dec 6.
  assert.deepEqual(liveDates(new Date("2026-12-06T04:00:00Z")), ["2026-12-06", "2026-12-05"]);
  assert.deepEqual(liveDates(new Date("2026-12-03T17:00:00Z")), []);
  const later = liveDates(new Date("2027-03-01T17:00:00Z"));
  assert.deepEqual([later.length, later[0], later.at(-1)], [EVENINGS, "2027-03-02", "2027-02-01"]);
  const card = forecastCard(FORECAST);
  const [top] = FORECAST.rows;
  assert.deepEqual(card, {
    date: "2026-11-26", title: "Thu, Nov 26", flagged: String(FORECAST.flagged),
    unit: FORECAST.flagged === 1 ? "neighborhood flagged" : "neighborhoods flagged",
    top: `Highest chance: ${top.unit}, ${top.text}`, href: "?date=2026-11-26#map",
  });
  assert.equal(forecastCard({...FORECAST, flagged: 1}).unit, "neighborhood flagged");
});

test("Home's card shows the forecast the map shows, with the map's note when it is today's", () => {
  assert.deepEqual(homeCard(null), {state: "loading"});
  const detail = {date: "2026-11-26", forecast: FORECAST, kind: "", message: "", notice: ""};
  assert.deepEqual(homeCard(detail), {
    state: "ready", title: "Forecast for Thursday, November 26", count: `${FORECAST.flagged} of 24`,
    unit: "neighborhoods flagged", line: homeCard(detail).line, note: "",
  });
  const names = FORECAST.rows.filter((row) => row.flagged).map((row) => row.unit);
  assert.ok(homeCard(detail).line.startsWith(names[0]), homeCard(detail).line);
  const today = {...detail, notice: "The forecast for Friday, November 27, 2026 is not published yet."};
  assert.equal(homeCard(today).note, today.notice);
  assert.equal(homeCard({date: "2026-11-26", forecast: FORECAST}).note, "");
});

test("Home's card on a quiet day gives the highest chance, and without a forecast the map's own reason", () => {
  const quiet = {...FORECAST, flagged: 0, rows: FORECAST.rows.map((row) => ({...row, flagged: false}))};
  const card = homeCard({date: "2026-11-26", forecast: quiet, kind: "", message: "", notice: ""});
  assert.equal(card.count, "0 of 24");
  assert.match(card.line, /has the highest chance|share the highest chance/);
  assert.deepEqual(homeCard({date: "2026-12-09", forecast: null, kind: "missing", message: "Not published yet."}),
    {state: "failed", title: "No forecast to show", text: "Not published yet."});
  assert.deepEqual(homeCard({date: "2026-12-09", forecast: null, kind: "network"}),
    {state: "failed", title: "The forecast service is unreachable", text: ""});
});
