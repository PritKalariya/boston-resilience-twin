// The Research view's rules (#172, #239, future work): the shape of the experiment's results file, the map's
// classes and comparisons, the four numbers, the chart of every version and the plain-words answer. On a small
// made-up file: five neighborhoods, today's model, one LightGBM version and two networks.

import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import {test} from "node:test";

import {
  RESEARCH_COMPARES, RESEARCH_FAR, RESEARCH_LINKS, RESEARCH_NEAR, RESEARCH_PATH, loadResearch, researchBaselineNote,
  researchCard, researchClass, researchCount, researchDots, researchFailure, researchLegend, researchMeta,
  researchNeighbors, researchProblem, researchRows, researchSplit, researchTakeaways, researchTiles, researchUnits,
  researchVerdict, researchVersion, researchVersionRows,
} from "../insights.mjs";

const version = (id, family, name, pick, test, pickF1 = 0.3435294117647058, testF1 = 0.4533715925394548) => ({
  id, family, name, pick_pr_auc: pick, test_pr_auc: test, pick_f1: pickF1, test_f1: testF1, fairness_gap: 0.043454,
});
// A gains 0.06 on today's model and 0.01 on no links; B 0.03 and 0.03; C loses 0.08 and 0.03; D has no surge day
// and E too few to score.
const RESEARCH = {
  run: {date: "2026-12-06", data_version: "sha256:cf3945f8e2c9771b9fd0b0f35ad1959b8cb5dd9c16ec2833be340f47aa741f75",
    machine: "one laptop (CPU)", seeds: 3},
  periods: {train: "2015 to 2023", pick: "2024", test: "January 2025 to June 2026"},
  reference: "L0", network: "G3", no_links: "G0",
  versions: [
    version("G0", "network", "Network, no links", 0.33, 0.645),
    version("L0", "today", "Today's model (LightGBM)", 0.337, 0.607),
    version("L1", "lightgbm", "LightGBM + border neighbors", 0.339, 0.596),
    version("G3", "network", "Network + both", 0.3302, 0.652, 0.3393602225312934, 0.4709219858156028),
  ],
  baseline: {name: "Seasonal baseline", pick_pr_auc: 0.0624964590817394, test_pr_auc: 0.0806559786152326},
  units: [
    {unit: "A", test_surges: 30, pr_auc: {G0: 0.6, L0: 0.55, L1: 0.5, G3: 0.61}},
    {unit: "B", test_surges: 12, pr_auc: {G0: 0.5, L0: 0.5, L1: 0.5, G3: 0.53}},
    {unit: "C", test_surges: 5, pr_auc: {G0: 0.4, L0: 0.45, L1: 0.4, G3: 0.37}},
    {unit: "D", test_surges: 0, pr_auc: {G0: null, L0: null, L1: null, G3: null}},
    {unit: "E", test_surges: 4, pr_auc: {G0: 0.9, L0: 0.1, L1: 0.1, G3: 0.9}},
  ],
  graph: {border: [["A", "B"], ["B", "C"]], alike: [["A", "C"]], no_border_link: ["D", "E"],
    no_alike_link: ["B", "D", "E"]},
  seed_spread: 0.0234, min_test_surges: 5,
};
// The experiment's own results, as the page ships them (Frontend/research.json).
const SHIPPED = JSON.parse(readFileSync(new URL("../research.json", import.meta.url), "utf8"));
const copy = (value) => structuredClone(value);
const answer = (status, body) => async () => ({status, ok: status >= 200 && status < 300, json: async () => body});

test("the research file ships beside the page, and its shape is checked before the view shows it", () => {
  assert.equal(RESEARCH_PATH, "research.json");
  assert.equal(researchProblem(SHIPPED), "");
  assert.deepEqual([SHIPPED.run.date, SHIPPED.units.length, SHIPPED.versions.length], ["2026-12-06", 24, 10]);
  assert.equal(researchProblem(RESEARCH), "");
  const broken = (change) => {
    const doc = copy(RESEARCH);
    change(doc);
    return researchProblem(doc);
  };
  assert.equal(researchProblem([]), "the answer is not an object");
  assert.equal(broken((doc) => delete doc.run.seeds), "it does not say where and when it ran");
  assert.equal(broken((doc) => delete doc.periods.test), "it does not name its periods");
  assert.equal(broken((doc) => { doc.versions = []; }), "it lists no versions");
  assert.equal(broken((doc) => { doc.versions[0].family = "forest"; }), "a version has no id, name or family");
  assert.equal(broken((doc) => { doc.versions[1].test_pr_auc = 1.2; }), "version L0 lacks a score");
  assert.equal(broken((doc) => { doc.versions[2].fairness_gap = null; }), "version L1 lacks a score");
  assert.equal(broken((doc) => { doc.versions[2].id = "G0"; }), "a version appears twice");
  assert.equal(broken((doc) => { doc.network = "G9"; }), "its network version is not among the versions");
  assert.equal(broken((doc) => { doc.no_links = "G9"; }), "its no links version is not among the versions");
  assert.equal(broken((doc) => { doc.baseline.test_pr_auc = "0.08"; }), "the baseline has no name or score");
  assert.equal(broken((doc) => { doc.units = []; }), "it lists no neighborhoods");
  assert.equal(broken((doc) => { doc.units[0].test_surges = -1; }), "a neighborhood has no name or surge count");
  assert.equal(broken((doc) => delete doc.units[1].pr_auc.G3), "B lacks a score for a version");
  assert.equal(broken((doc) => { doc.graph.border.push(["A", "Z"]); }), "a link does not join two of its neighborhoods");
  assert.equal(broken((doc) => { doc.graph.alike.push(["A", "A"]); }), "a link does not join two of its neighborhoods");
  assert.equal(broken((doc) => delete doc.min_test_surges), "it has no surge floor or spread between training runs");
});

test("loading the research file: the results, or why not, as the other views say it", async () => {
  assert.deepEqual(await loadResearch({fetchImpl: answer(200, RESEARCH)}), {ok: true, research: RESEARCH});
  assert.deepEqual(await loadResearch({fetchImpl: answer(404, null)}), {ok: false, kind: "missing", detail: ""});
  assert.deepEqual(await loadResearch({fetchImpl: answer(200, {...RESEARCH, units: []})}),
    {ok: false, kind: "malformed", detail: "it lists no neighborhoods"});
  assert.deepEqual(await loadResearch({fetchImpl: async () => { throw new Error("offline"); }}),
    {ok: false, kind: "network", detail: ""});
  assert.equal(researchFailure("missing").title, "No research results to show");
  assert.deepEqual(researchFailure("malformed", "it lists no neighborhoods"),
    {title: "The research results cannot be shown", text: "It lists no neighborhoods."});
  assert.equal(researchFailure("server", "error 500").text, "The service answered with error 500. Try again in a few minutes.");
  assert.equal(researchFailure("network").text, "The service could not be reached. Try again in a few minutes.");
});

test("a difference in PR-AUC is one of five classes, about the same within 0.02", () => {
  assert.deepEqual([RESEARCH_NEAR, RESEARCH_FAR], [0.02, 0.05]);
  assert.deepEqual([0.08, 0.05, 0.049, 0.02, 0.0199, 0, -0.0199, -0.02, -0.049, -0.05, -0.3].map(researchClass),
    [2, 2, 1, 1, 0, 0, 0, -1, -1, -2, -2]);
  assert.deepEqual([null, undefined, Number.NaN, "0.1"].map(researchClass), [null, null, null, null]);
});

test("each comparison scores the neighborhoods with enough surge days, and counts how they split", () => {
  assert.deepEqual(Object.keys(RESEARCH_COMPARES), ["model", "links"]);
  assert.deepEqual(researchUnits(RESEARCH, "model").map(({unit, cls}) => [unit, cls]),
    [["A", 2], ["B", 1], ["C", -2], ["D", null], ["E", null]]);
  assert.deepEqual(researchUnits(RESEARCH, "links").map(({unit, cls}) => [unit, cls]),
    [["A", 0], ["B", 1], ["C", -1], ["D", null], ["E", null]]);
  const model = researchCount(RESEARCH, "model");
  assert.deepEqual({...model, median: model.median.toFixed(3)}, {of: 3, up: 2, same: 0, down: 1, better: 2, median: "0.030"});
  assert.deepEqual(researchLegend(RESEARCH, "model").map(({cls, label, count}) => [cls, label, count]), [
    [2, "Network better by 0.05 or more", 1], [1, "Network better by 0.02 to 0.05", 1],
    [0, "About the same, within 0.02", 0], [-1, "Today's model better by 0.02 to 0.05", 0],
    [-2, "Today's model better by 0.05 or more", 1], [null, "Fewer than 5 surge days to score", 2],
  ]);
  assert.equal(researchLegend(RESEARCH, "links")[0].label, "Neighbors helped by 0.05 or more");
  assert.deepEqual(researchSplit(RESEARCH, "links"), {
    title: "With neighbors vs without", value: "1 of 3",
    detail: "neighborhoods up by 0.02 or more in PR-AUC; 1 about the same, 1 down", median: "Median difference +0.010",
  });
  const none = copy(RESEARCH);
  for (const row of none.units) row.test_surges = 0;
  assert.deepEqual(researchSplit(none, "model"), {title: "Network vs today's model", value: "0 of 0",
    detail: "neighborhoods up by 0.02 or more in PR-AUC; 0 about the same, none down", median: ""});
});

test("a neighborhood's hover and the table: its scores, its class in words, its links", () => {
  assert.deepEqual(researchNeighbors(RESEARCH, "B"), {border: ["A", "C"], alike: []});
  assert.deepEqual(researchCard(RESEARCH, "A", "model"), {
    unit: "A", cls: 2, scored: true, words: "Network better by 0.05 or more",
    scores: [["Network + both", "0.610"], ["Today's model (LightGBM)", "0.550"], ["Difference", "+0.060"]],
    surges: "30 surge days on the test days", border: ["B"], alike: ["C"],
  });
  assert.deepEqual(researchCard(RESEARCH, "C", "links").scores.at(-1), ["Difference", "−0.030"]);
  assert.deepEqual(researchCard(RESEARCH, "D", "model"), {
    unit: "D", cls: null, scored: false, words: "Fewer than 5 surge days to score", scores: [],
    surges: "0 surge days on the test days", border: [], alike: [],
  });
  assert.equal(researchCard({...RESEARCH, units: [{...RESEARCH.units[1], test_surges: 1}]}, "B", "model").surges,
    "1 surge day on the test days");
  assert.equal(researchCard(RESEARCH, "Z", "model"), null);
  assert.deepEqual(researchRows(RESEARCH, "model").map(({unit, diff, mine, other}) => [unit, diff, mine, other]), [
    ["A", "+0.060", "0.610", "0.550"], ["B", "+0.030", "0.530", "0.500"], ["C", "−0.080", "0.370", "0.450"],
    ["D", "Not scored", "", ""], ["E", "Not scored", "0.900", "0.100"],
  ]);
});

test("the four numbers and the one-line answer follow the numbers, 2024 included", () => {
  assert.deepEqual(researchTiles(RESEARCH).map(({title, value}) => [title, value]), [
    ["Network vs today's model", "2 of 3"], ["PR-AUC on the test days", "0.652"],
    ["With neighbors vs without", "1 of 3"], ["On 2024, which picks the model", "No gain"],
  ]);
  assert.equal(researchTiles(RESEARCH)[3].detail, "PR-AUC 0.330 against 0.337, so the forecast keeps today's model");
  assert.equal(researchVerdict(RESEARCH), "Promising, not proven: the network did better on the test days, but not on "
    + "2024, the year that picks the model.");
  const better = copy(RESEARCH);
  researchVersion(better, "G3").pick_pr_auc = 0.36;
  assert.deepEqual(researchTiles(better)[3], {title: "On 2024, which picks the model", value: "Better",
    detail: "PR-AUC 0.360 against 0.337"});
  assert.equal(researchVerdict(better), "The network did better on 2024 and on the test days.");
  const worse = copy(RESEARCH);
  researchVersion(worse, "G3").pick_pr_auc = 0.3;
  researchVersion(worse, "G3").test_pr_auc = 0.6;
  assert.equal(researchTiles(worse)[3].value, "Worse");
  assert.equal(researchVerdict(worse), "The network did not do clearly better than today's model.");
});

test("the chart of every version: today's model first, two panels of one width, ticks every 0.02", () => {
  const {rows, panels} = researchDots(RESEARCH);
  assert.deepEqual(rows.map((row) => [row.id, row.familyName]), [["L0", "Today's model"],
    ["L1", "LightGBM + neighbor inputs"], ["G0", "Network"], ["G3", "Network"]]);
  assert.deepEqual(rows[0].tip, ["2024: PR-AUC 0.337, F1 0.344", "Test days: PR-AUC 0.607, F1 0.453"]);
  assert.deepEqual(panels.map(({key, title, low, high, ticks, reference}) => [key, title, low, high, ticks, reference]), [
    ["pick", "2024: picks the model", 0.28, 0.38, [0.28, 0.3, 0.32, 0.34, 0.36, 0.38], 0.337],
    ["test", "Test days: scored once", 0.56, 0.66, [0.56, 0.58, 0.6, 0.62, 0.64, 0.66], 0.607],
  ]);
  // Whatever the scores, every value lies inside its panel.
  for (let top = 0.6; top < 0.9; top += 0.0137) {
    const moved = copy(RESEARCH);
    researchVersion(moved, "G3").test_pr_auc = top;
    researchVersion(moved, "G0").pick_pr_auc = top / 2;
    const dots = researchDots(moved);
    for (const panel of dots.panels) {
      const values = dots.rows.map((row) => row[panel.key]);
      assert.ok(panel.low <= Math.min(...values) && panel.high >= Math.max(...values), `${panel.key} at ${top}`);
      assert.equal(panel.ticks.length, Math.round((panel.high - panel.low) / 0.02) + 1);
    }
    const [first, second] = dots.panels.map((panel) => Math.round((panel.high - panel.low) * 100));
    assert.equal(first, second);
  }
  assert.deepEqual(researchVersionRows(RESEARCH)[0], {name: "Today's model (LightGBM)",
    cells: ["0.337", "0.607", "0.344", "0.453", "0.043"]});
  assert.equal(researchBaselineNote(RESEARCH), "The seasonal baseline, the simple forecast every model must beat, "
    + "scores 0.062 on 2024 and 0.081 on the test days, off this scale. Two training runs of one network differ by "
    + "up to 0.023 on the test days.");
});

test("what it means, in plain words chosen by the numbers, and where it ran", () => {
  assert.deepEqual(researchTakeaways(RESEARCH), [
    "On the test days (January 2025 to June 2026) the network ranked surge days better than today's model: PR-AUC "
      + "0.652 against 0.607, up by 0.02 or more in 2 of 3 neighborhoods.",
    "Most of that comes from the network itself, not the map: with no links it already reaches 0.645. Adding the "
      + "links changed 1 of 3 neighborhoods by less than 0.02, and their median gain, +0.010, is smaller than the "
      + "gap between two training runs of one network (up to 0.023).",
    "Neighbor inputs did not help LightGBM: its version with them scored 0.596 on the test days, against 0.607 "
      + "without.",
    "On 2024, the year that picks the model, the network did not do better: PR-AUC 0.330 against 0.337. So the "
      + "forecast keeps today's model.",
    "A likely reason the map adds so little, not tested here: a storm reaches the whole city at once.",
    "Next, as future work: run the network beside today's model on the live evening forecasts. Using it would be a "
      + "team decision.",
  ]);
  // Other results print other sentences: no gain on the test days, links that matter, a better 2024, and LightGBM
  // versions that did help.
  const other = copy(RESEARCH);
  researchVersion(other, "G3").test_pr_auc = 0.6;
  researchVersion(other, "G0").test_pr_auc = 0.55;
  researchVersion(other, "G3").pick_pr_auc = 0.36;
  other.versions.push(version("L2", "lightgbm", "LightGBM + look-alike neighbors", 0.33, 0.62));
  for (const row of other.units) row.pr_auc.L2 = row.pr_auc.L1;
  const lines = researchTakeaways(other);
  assert.equal(lines[0], "On the test days (January 2025 to June 2026) the network did not rank surge days better "
    + "than today's model: PR-AUC 0.600 against 0.607.");
  assert.equal(lines[1], "The neighbor links moved 1 of 3 neighborhoods up by 0.02 or more, with a median gain of +0.010.");
  assert.equal(lines[2], "On 2024, the year that picks the model, the network also did better: PR-AUC 0.360 against 0.337.");
  assert.ok(!lines.some((line) => line.startsWith("Neighbor inputs")));
  const two = copy(RESEARCH);
  two.versions.push(version("L2", "lightgbm", "LightGBM + look-alike neighbors", 0.33, 0.583));
  for (const row of two.units) row.pr_auc.L2 = row.pr_auc.L1;
  assert.match(researchTakeaways(two)[2], /its versions with them scored 0\.583 to 0\.596 on the test days/);
  assert.equal(researchMeta(RESEARCH), "Run on one laptop (CPU) on Dec 6, 2026 · data version cf3945f8 · networks "
    + "averaged over 3 training runs · trained on 2015 to 2023, picked on 2024, scored once on January 2025 to June 2026.");
  assert.deepEqual(Object.keys(RESEARCH_LINKS), ["border", "alike"]);
});
