// Pure rules for the page's views (#172, #239): no DOM and no map library, so Node's test runner checks all
// of it (Frontend/tests/insights.test.mjs, research.test.mjs). views.mjs, home.mjs, brief.mjs, health.mjs,
// history.mjs, charts.mjs and research.mjs draw what these functions return.

import {
  addDays, barScale, bostonTomorrow, cutIsExact, cutText, dateLabel, failureTitle, forecastLine, heroCount, isDate,
  probabilityText, resultLine,
} from "./forecast.mjs";

// The views, in tab order. Home is the site's first page. A view's tab shows only once its page is built
// (index.html marks the others hidden), so `shown` below is the views a reader can reach.
export const VIEWS = ["home", "map", "brief", "history", "health", "research"];

// The view a link opens: the shown view its hash names (#map, #brief, #history, #health, #research or #home).
// Without one, a link with a date opens the map, as every dated link did before Home existed; any other link
// opens Home, or the map while Home is not built.
export function viewOf(hash, shown = VIEWS, search = "") {
  const name = String(hash ?? "").replace(/^#/, "");
  if (shown.includes(name)) return name;
  if (new URLSearchParams(search).has("date")) return "map";
  return shown.includes("home") ? "home" : "map";
}

// The hash a view writes. Home has none, so the site's address stays bare, unless the link has a date: a dated
// link with no hash opens the map, so Home keeps #home there.
export function hashOf(view, search = "") {
  if (view !== "home") return `#${view}`;
  return new URLSearchParams(search).has("date") ? "#home" : "";
}

// Where the arrow keys, Home and End move the tabs from `current` (the WAI-ARIA tabs pattern), over the shown
// tabs only and wrapping at the ends; null for any other key.
export function viewAfterKey(current, key, shown = VIEWS) {
  const at = shown.indexOf(current);
  const to = {ArrowRight: at + 1, ArrowLeft: at - 1, Home: 0, End: shown.length - 1}[key];
  return to === undefined ? null : shown[(to + shown.length) % shown.length];
}

// The brief (docs/contracts/agent-brief.md), from the agent service (#173).

const BUCKET = "gs://boston-resilience-twin-data/";
const MPS_PER_MPH = 0.44704; // exactly, as Agents/src/agents/brief.py converts the gust
const MM_PER_INCH = 25.4;
// Python's \w in a str pattern, which the critic's whole-number rule uses (Agents/src/agents/checks.py).
const WORD = String.raw`\p{L}\p{N}_`;
// A number written in the text, or an input's column name such as tree_rel7.
const TOKEN = new RegExp(String.raw`(?<![${WORD}.])[0-9]+(?:\.[0-9]+)?(?![${WORD}]|\.\p{Nd})`
  + String.raw`|(?<![${WORD}])[a-z][a-z0-9]*(?:_[a-z0-9]+)+(?![${WORD}])`, "gu");

// The first forecast with a brief: the agent's first evening in the evening run, 2026-12-06 (#173).
export const FIRST_BRIEF = "2026-12-07";

// brt-web's route for a date's brief, beside forecasts/{date}.
export function briefPath(date) {
  return `briefs/${date}`;
}

// The inputs the agent names with a flag, in Agents/config/feature_labels.csv's order (a test holds the kinds and
// labels equal): the kind, which sets the unit; a few words for the page; the agent's own words; and the days the
// value covers, counted from the forecast date (Data-Pipeline/config/feature_catalog.csv).
const FEATURES = [
  ["snow_ice_rel_last", "ratio", "Snow and ice requests yesterday",
    "snow and ice requests yesterday as a multiple of the neighborhood's usual level", -2, -2],
  ["snow_ice_rel3", "ratio", "Snow and ice requests, past 3 days",
    "snow and ice requests over the three days up to yesterday as a multiple of the neighborhood's usual level", -4, -2],
  ["snow_ice_rel7", "ratio", "Snow and ice requests, past week",
    "snow and ice requests over the week up to yesterday as a multiple of the neighborhood's usual level", -8, -2],
  ["snow_ice_rel28", "ratio", "Snow and ice requests, past 4 weeks",
    "snow and ice requests over the four weeks up to yesterday as a multiple of the neighborhood's usual level", -29, -2],
  ["tree_rel_last", "ratio", "Tree requests yesterday",
    "tree requests yesterday as a multiple of the neighborhood's usual level", -2, -2],
  ["tree_rel3", "ratio", "Tree requests, past 3 days",
    "tree requests over the three days up to yesterday as a multiple of the neighborhood's usual level", -4, -2],
  ["tree_rel7", "ratio", "Tree requests, past week",
    "tree requests over the week up to yesterday as a multiple of the neighborhood's usual level", -8, -2],
  ["tree_rel28", "ratio", "Tree requests, past 4 weeks",
    "tree requests over the four weeks up to yesterday as a multiple of the neighborhood's usual level", -29, -2],
  ["alert_snow_ice_count", "count", "Winter storm alerts tomorrow",
    "National Weather Service winter storm, ice and blizzard alerts in effect tomorrow", 0, 0],
  ["alert_tree_count", "count", "Wind and storm alerts tomorrow",
    "National Weather Service wind, thunderstorm and tropical storm alerts in effect tomorrow", 0, 0],
  ["alert_flooding_count", "count", "Flood alerts tomorrow",
    "National Weather Service flood, coastal flood and storm alerts in effect tomorrow", 0, 0],
  ["wx_precip_mm", "amount", "Precipitation tomorrow", "forecast precipitation tomorrow in millimeters", 0, 0],
  ["wx_snowfall_mm", "amount", "Snowfall tomorrow", "forecast snowfall tomorrow in millimeters", 0, 0],
  ["wx_gust_max_ms", "gust", "Strongest gust tomorrow", "forecast strongest wind gust tomorrow in meters per second",
    0, 0],
];
export const FEATURE_WORDS = Object.fromEntries(FEATURES.map(([feature, kind, words, label, from, to]) =>
  [feature, {kind, words, label, from, to}]));

const capitalize = (text) => text.charAt(0).toUpperCase() + text.slice(1);
const shortData = (version) => String(version).replace(/^sha256:/, "").slice(0, 12);
const isObject = (value) => value !== null && typeof value === "object" && !Array.isArray(value);
const isNumber = (value) => typeof value === "number" && Number.isFinite(value);
const isCount = (value) => Number.isInteger(value) && value >= 0;
const isDay = (value) => isDate(value);
const isMetric = (metric) => isObject(metric)
  && (isNumber(metric.value) ? metric.reason === null : metric.value === null && typeof metric.reason === "string");
const DAY = new Intl.DateTimeFormat("en-US", {timeZone: "UTC", month: "short", day: "numeric"});
const dayText = (date) => DAY.format(new Date(`${date}T00:00:00Z`));

// An input's value as a card shows it: the claim's display, the very number the text shows, with its unit.
export function inputText(feature, display, value) {
  const kind = FEATURE_WORDS[feature]?.kind;
  if (kind === "ratio") return `${display}× usual`;
  if (kind === "count") return `${display} ${display === "1" ? "alert" : "alerts"}`;
  if (kind === "amount") return `${display} mm (${(value / MM_PER_INCH).toFixed(2)} in)`;
  if (kind === "gust") return `${display} m/s (${Math.round(value / MPS_PER_MPH)} mph)`;
  return display;
}

// The days an input covers, so "yesterday" and "tomorrow" need no working out: "Nov 18 to Nov 24".
export function inputDays(feature, date) {
  const words = FEATURE_WORDS[feature];
  if (!words) return "";
  const [from, to] = [words.from, words.to].map((offset) => dayText(addDays(date, offset)));
  return from === to ? from : `${from} to ${to}`;
}

// What a hover on an input shows: its words, the agent's own words, and the days it covers.
export function inputTip(feature, date) {
  const words = FEATURE_WORDS[feature];
  if (!words) return [{text: feature, strong: true}];
  return [{text: words.words, strong: true}, {text: `${capitalize(words.label)}.`}, {text: inputDays(feature, date)}];
}

// The three files a claim may cite (the contract's "Allowed source files"), by kind; any other is not allowed.
const SOURCES = [
  [/^forecasts\/[0-9]{4}-[0-9]{2}-[0-9]{2}\.parquet$/, "forecast", "Forecast file"],
  [/^dvc\/files\/md5\/[0-9a-f]{2}\/[0-9a-f]{30}$/, "inputs", "Forecast inputs file"],
  [/^monitoring\/[0-9]{4}-[0-9]{2}-[0-9]{2}\.json$/, "monitoring", "Monitoring file"],
];

export function sourceOf(file) {
  const path = String(file).startsWith(BUCKET) ? String(file).slice(BUCKET.length) : "";
  const [, kind, label] = SOURCES.find(([pattern]) => pattern.test(path)) ?? [null, "other", "Not an allowed file"];
  return {kind, label, path: path || String(file)};
}

const METRIC_WORDS = {f1: "F1 score", recall: "Surges caught (recall)", precision: "Flags that were surges (precision)"};

function claimWhat({source: {field, row}}, kind) {
  const unit = isObject(row) ? row.unit : "";
  const about = (words) => (unit ? `${unit} · ${words}` : words);
  if (kind === "forecast" && field === "threshold") return "Flag threshold";
  if (kind === "forecast" && field === "probability") return about("Chance of a surge");
  if (kind === "inputs") return about(FEATURE_WORDS[field]?.words ?? field);
  const metric = kind === "monitoring" ? field.match(/^windows\.(7|30)d\.(f1|recall|precision)\.value$/) : null;
  if (metric) return `${METRIC_WORDS[metric[2]]}, last ${metric[1]} days`;
  if (kind === "monitoring" && field === "fairness.gap.value") return "Fairness gap, last 30 days";
  return field;
}

// The critic's rule 3: the display stands in the text as a whole number, not inside a longer number or a word.
export function inText(text, display) {
  const escaped = display.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  return new RegExp(String.raw`(?<![${WORD}.])${escaped}(?![${WORD}]|\.\p{Nd})`, "u").test(text);
}

// One row per claim, in the brief's order, for the table and the hovers.
export function claimRows(brief) {
  return brief.claims.map((claim) => {
    const source = sourceOf(claim.source.file);
    return {
      id: claim.id, display: claim.display, value: String(claim.value), what: claimWhat(claim, source.kind),
      kind: source.kind, source: source.label, path: source.path, field: claim.source.field,
      inText: inText(brief.text, claim.display),
    };
  });
}

// The text in pieces: plain text; a number some claim shows (every claim with that display: one number can stand
// for several claims, such as one rain forecast for three neighborhoods); a number no claim gives a source; or
// an input's column name.
export function briefSegments(text, claims) {
  const segments = [];
  const plain = (piece) => {
    if (!piece) return;
    const last = segments.at(-1);
    if (last?.kind === "text") last.text += piece;
    else segments.push({kind: "text", text: piece});
  };
  let at = 0;
  for (const match of text.matchAll(TOKEN)) {
    const [token] = match;
    plain(text.slice(at, match.index));
    at = match.index + token.length;
    if (/^[0-9]/.test(token)) {
      const ids = claims.filter((claim) => claim.display === token).map((claim) => claim.id);
      segments.push(ids.length > 0 ? {kind: "claim", text: token, ids} : {kind: "unclaimed", text: token});
    } else if (Object.hasOwn(FEATURE_WORDS, token)) {
      segments.push({kind: "term", text: token, feature: token});
    } else {
      plain(token);
    }
  }
  plain(text.slice(at));
  return segments;
}

// What a hover on a number shows: what it is, its exact value and where it comes from.
export function claimTip(rows) {
  const lines = rows.slice(0, 3).map((row) => ({text: row.what, strong: true}));
  if (rows.length > 3) lines.push({text: `and ${rows.length - 3} more`, strong: true});
  const values = [...new Set(rows.map((row) => row.value))];
  lines.push({text: `${values.length > 1 ? "Exact values" : "Exact value"} ${values.join(", ")}`});
  for (const source of new Set(rows.map((row) => `${row.source}: ${row.field}`))) lines.push({text: source});
  return lines;
}

export const UNCLAIMED_TIP = [
  {text: "No source", strong: true},
  {text: "No claim gives this number a source, so no check compares it with a file."},
];

// The line over the table: whether every number in the text has a source and every claim is in the text.
export function briefCheck(rows, segments) {
  const missing = rows.filter((row) => !row.inText).map((row) => row.id);
  const loose = [...new Set(segments.filter((segment) => segment.kind === "unclaimed").map((segment) => segment.text))];
  const lines = [];
  if (missing.length === 1) lines.push(`Claim ${missing[0]} is not in the text.`);
  if (missing.length > 1) lines.push(`Claims ${missing.join(", ")} are not in the text.`);
  if (loose.length === 1) lines.push(`The number ${loose[0]} in the text has no source.`);
  if (loose.length > 1) lines.push(`The numbers ${loose.join(", ")} in the text have no source.`);
  if (lines.length > 0) return {ok: false, lines};
  return {ok: true, lines: ["Every number in the text has a source, and every claim is in the text."]};
}

// The claim for one association: the same neighborhood, input and value, citing the forecast inputs file.
function associationClaim(brief, unit, feature, value) {
  return brief.claims.find((claim) => claim.source.field === feature && claim.source.row?.unit === unit
    && claim.value === value && sourceOf(claim.source.file).kind === "inputs");
}

const HEALTH = [
  ["f1", "F1 score", "Surges caught and false alarms in one score, from 0 to 1.", /\.f1\.value$/],
  ["recall", "Surges caught", "The share of surge days the model flagged (recall).", /\.recall\.value$/],
  ["fairness_gap", "Fairness gap", "The difference in surges caught between higher- and lower-poverty neighborhoods.",
    /^fairness\.gap\.value$/],
];
// Why a health metric has no value, as the agent says it (REASON_WORDS in Agents/src/agents/brief.py).
export const BRIEF_REASONS = {
  "no data": "No forecast has been graded yet",
  "insufficient data": "Too few graded surges so far",
  "undefined": "Not defined for the forecasts graded so far",
};

// Why a brief cannot be shown, or "" when it can. The shape the contract gives, and an association without its
// claim, which would leave a card's number unsourced.
export function briefProblem(brief, date) {
  if (!isObject(brief)) return "the answer is not an object";
  if (brief.contract !== "brief/v1") return `the contract is ${JSON.stringify(brief.contract)}, not brief/v1`;
  if (brief.forecast_date !== date) return `the brief is for ${JSON.stringify(brief.forecast_date)}, not ${date}`;
  if (typeof brief.text !== "string" || brief.text.trim() === "") return "the text is missing";
  if (!Array.isArray(brief.flagged) || !Array.isArray(brief.claims)) return "flagged or claims is not a list";
  if (!isObject(brief.model_health) || !HEALTH.every(([name]) => isMetric(brief.model_health[name]))) {
    return "model_health is not the three metrics";
  }
  const ids = new Set();
  for (const claim of brief.claims) {
    if (!isObject(claim) || typeof claim.id !== "string" || !isNumber(claim.value) || typeof claim.display !== "string"
      || !isObject(claim.source) || typeof claim.source.file !== "string" || typeof claim.source.field !== "string") {
      return "a claim is not an id, a value, a display and a source";
    }
    if (ids.has(claim.id)) return `claim ${claim.id} appears twice`;
    ids.add(claim.id);
  }
  for (const flag of brief.flagged) {
    if (!isObject(flag) || typeof flag.unit !== "string" || !isNumber(flag.probability)
      || !Array.isArray(flag.associations)) {
      return "a flagged neighborhood is not a unit, a probability and its inputs";
    }
    for (const input of flag.associations) {
      if (!isObject(input) || typeof input.feature !== "string" || !isNumber(input.value)) {
        return `${flag.unit}: an input is not a name and a number`;
      }
      if (!associationClaim(brief, flag.unit, input.feature, input.value)) {
        return `${flag.unit}: ${input.feature} has no claim`;
      }
    }
  }
  return "";
}

// "Forecast for Thursday, November 26, 2026, written the evening before · Model version 1 · Data 7ea796239d55".
export function briefMeta(brief) {
  return `Forecast for ${dateLabel(brief.forecast_date)}, written the evening before · Model version `
    + `${brief.model_version} · Data ${shortData(brief.data_version)}`;
}

// A brief written for another run of the forecast the map shows (the contract's "A rerun of the forecast"), in
// words, or "" when it matches: the model, the data, and the flagged neighborhoods with their chances.
export function briefMismatch(brief, forecast) {
  const differs = [];
  if (brief.model_version !== forecast.modelVersion) {
    differs.push(`model version ${brief.model_version}, not ${forecast.modelVersion}`);
  }
  if (brief.data_version !== forecast.dataVersion) {
    differs.push(`data ${shortData(brief.data_version)}, not ${shortData(forecast.dataVersion)}`);
  }
  const flagged = forecast.rows.filter((row) => row.flagged);
  const same = flagged.length === brief.flagged.length && flagged.every((row, index) =>
    row.unit === brief.flagged[index].unit && row.probability === brief.flagged[index].probability);
  if (!same) differs.push("other flagged neighborhoods or chances");
  if (differs.length === 0) return "";
  return `This brief was written for another run of this forecast: ${differs.join("; ")}. Its numbers may not `
    + "match the map.";
}

// One card per flagged neighborhood, most probable first: the brief's chance, printed as the map prints it, its
// bar on the map's scale, and the inputs the brief names with it.
export function briefCards(brief, forecast) {
  const scale = barScale(forecast.rows.map((row) => row.probability), forecast.threshold);
  return brief.flagged.map((flag) => ({
    unit: flag.unit,
    text: probabilityText(flag.probability, forecast.threshold),
    share: Math.min(1, flag.probability / scale),
    inputs: flag.associations.map(({feature, value}) => {
      const claim = associationClaim(brief, flag.unit, feature, value);
      return {
        feature, words: FEATURE_WORDS[feature]?.words ?? feature,
        value: inputText(feature, claim?.display ?? String(value), value),
      };
    }),
  }));
}

// A health metric's value as the brief's text shows it: the claim that cites it, else two decimals, as the agent
// writes it (Agents/config/brief.csv, decimals_health).
function healthValue(brief, field, value) {
  const claim = brief.claims.find((found) => sourceOf(found.source.file).kind === "monitoring"
    && field.test(found.source.field) && found.value === value);
  return claim ? claim.display : value.toFixed(2);
}

// The model health the brief copied: each metric's value as the text shows it, or why there is none. When all
// three share one reason it is said once, under them.
export function briefHealth(brief) {
  const rows = HEALTH.map(([name, title, about, field]) => {
    const {value, reason} = brief.model_health[name];
    if (value === null) {
      return {name, title, about, value: "Not measured yet", reason: BRIEF_REASONS[reason] ?? reason, measured: false};
    }
    return {name, title, about, value: healthValue(brief, field, value), reason: "", measured: true};
  });
  const reasons = new Set(rows.map((row) => row.reason));
  if (rows.some((row) => row.measured) || reasons.size > 1) return {rows, shared: ""};
  return {rows: rows.map((row) => ({...row, reason: ""})), shared: rows[0].reason};
}

// In plain words (#239): the brief and the model health for a reader who does not know the model's terms, as
// the lines the Brief and Model health views put first. Every number comes from the brief or the forecast, as the
// cards show it; the inputs go with the flags and never cause them; and no number is called good or bad, since
// that line would be a threshold, and those are #170's.

const PLAIN_DAY = new Intl.DateTimeFormat("en-US", {timeZone: "UTC", weekday: "long", month: "long", day: "numeric"});
const SURGE_WORDS = "far more 311 requests about snow and ice, or about trees, than usual for the time of year";
export const PLAIN_ADVICE = "this is advice, not a warning, and a person reviews every recommendation. Official "
  + "warnings come from the City of Boston and the National Weather Service.";
// Why a health number has no value, as a reader would say it.
const PLAIN_REASONS = {
  "no data": "no forecast has been graded so far",
  "insufficient data": "too few surges have been graded so far",
  "undefined": "the forecasts graded so far cannot give a number",
};
// One alert of each kind, and the two kinds of request ratio, in FEATURES' order.
const PLAIN_ALERTS = [
  ["alert_snow_ice_count", "winter storm alert"], ["alert_tree_count", "wind or storm alert"],
  ["alert_flooding_count", "flood alert"],
];
const PLAIN_RATIOS = [["snow_ice_rel", "Snow and ice requests"], ["tree_rel", "Tree requests"]];
// The most neighborhoods a line names before "and 2 more".
const PLAIN_NAMES = 4;

// "A", "A and B", "A, B and C"; past `most` items, "A, B, C, D and 2 more".
function plainList(items, most = Infinity) {
  if (items.length > most) return `${items.slice(0, most).join(", ")} and ${items.length - most} more`;
  return items.length === 1 ? items[0] : `${items.slice(0, -1).join(", ")} and ${items.at(-1)}`;
}

// What goes with the flags, in words: the alerts, the rain or snow, the strongest gust, then where storm requests
// have been above usual. An alert count or an amount that differs between neighborhoods is "up to" the highest. A
// ratio counts only when its shown value is above 1.0, as the agent names them (ADR-044 decision 3).
function plainInputs(brief, flagged) {
  const values = (feature) => flagged.flatMap((flag) => flag.associations
    .filter((input) => input.feature === feature).map((input) => input.value));
  const upTo = (found) => (new Set(found).size > 1 ? "up to " : "");
  const alerts = PLAIN_ALERTS.flatMap(([feature, words]) => {
    const found = values(feature);
    if (found.length === 0) return [];
    const most = Math.max(...found);
    return [most === 1 ? `a ${words}` : `${upTo(found)}${most} ${words}s`];
  });
  const amount = (feature, words) => {
    const found = values(feature);
    if (found.length === 0) return [];
    return [`${upTo(found)}${(Math.max(...found) / MM_PER_INCH).toFixed(2)} inches of ${words}`];
  };
  const gusts = values("wx_gust_max_ms");
  const weather = [
    ...(alerts.length > 0 ? [`${plainList(alerts)} from the National Weather Service`] : []),
    ...amount("wx_precip_mm", "precipitation (rain or snow)"),
    ...amount("wx_snowfall_mm", "snow"),
    ...(gusts.length > 0 ? [`gusts up to ${Math.round(Math.max(...gusts) / MPS_PER_MPH)} mph`] : []),
  ];
  const above = (flag, prefix) => flag.associations.some(({feature, value}) => feature.startsWith(prefix)
    && FEATURE_WORDS[feature]?.kind === "ratio"
    && Number(associationClaim(brief, flag.unit, feature, value)?.display ?? value) > 1);
  const ratios = PLAIN_RATIOS.flatMap(([prefix, words]) => {
    const units = flagged.filter((flag) => above(flag, prefix)).map((flag) => flag.unit);
    return units.length > 0 ? [`${words} have been above usual lately in ${plainList(units, PLAIN_NAMES)}.`] : [];
  });
  const parts = [...(weather.length > 0 ? [`${plainList(weather)}.`] : []), ...ratios];
  return parts.length > 0 ? parts.join(" ") : "the brief names none.";
}

// The Brief view's first box, one {lead, text} a line (the view puts the lead in bold): what is flagged and for
// which day, the chances and the flag threshold, what goes with the flags, how the model is doing, and that a
// person decides. On a quiet day, the highest chance instead of the flags.
export function plainBrief(brief, forecast) {
  const day = PLAIN_DAY.format(new Date(`${brief.forecast_date}T00:00:00Z`));
  const flagged = [...brief.flagged].sort((a, b) => b.probability - a.probability || (a.unit < b.unit ? -1 : 1));
  const rule = `A neighborhood is flagged once its chance reaches ${cutIsExact(forecast.threshold) ? "" : "about "}`
    + `${cutText(forecast.threshold)}.`;
  const lines = [];
  if (flagged.length === 0) {
    const [top] = forecast.rows;
    const tied = forecast.rows.filter((row) => row.probability === top.probability).map((row) => row.unit);
    const where = tied.length > 3 ? `${tied.length} neighborhoods` : plainList(tied);
    lines.push(
      {lead: `No neighborhood is flagged for ${day}.`,
        text: `A flag would mean a neighborhood may get ${SURGE_WORDS}.`},
      {lead: "Chance of a surge:", text: `the highest is ${top.text}, in ${where}. ${rule}`},
    );
  } else {
    const one = flagged.length === 1;
    const chance = (flag) => `${flag.unit} (${probabilityText(flag.probability, forecast.threshold)})`;
    const rest = flagged.length - 3;
    const chances = rest > 0
      ? `highest in ${plainList(flagged.slice(0, 3).map(chance))}; the other ${rest === 1 ? "one is" : `${rest} are`} `
        + "in the cards below."
      : `${plainList(flagged.map(chance))}.`;
    lines.push(
      {
        lead: `${flagged.length} of Boston's ${forecast.rows.length} neighborhoods ${one ? "is" : "are"} flagged `
          + `for ${day}.`,
        text: `${one ? flagged[0].unit : "They"} may get ${SURGE_WORDS}.`,
      },
      {lead: "Chance of a surge:", text: `${chances} ${rule}`},
      {lead: one ? "What goes with this flag:" : "What goes with these flags:", text: plainInputs(brief, flagged)},
    );
  }
  lines.push({lead: "How the model is doing:", text: plainHealth(brief)}, {lead: "Keep in mind:", text: PLAIN_ADVICE});
  return lines;
}

// Surges caught (recall) as a reader would say it: none, fewer than 1 in 10, about 7 in 10, nearly every, every.
export function caughtText(recall) {
  if (recall === 0) return "none of the surges";
  if (recall === 1) return "every surge";
  const tenths = Math.round(recall * 10);
  if (tenths === 0) return "fewer than 1 in 10 surges";
  if (tenths === 10) return "nearly every surge";
  return `about ${tenths} in 10 surges`;
}

// How the model is doing, without its terms: surges caught, the F1 score as caught and false alarms counted
// together, and the fairness gap, each as the brief gives it or why it has none; one line when all three share
// their reason.
export function plainHealth(brief) {
  const health = brief.model_health;
  const metrics = HEALTH.map(([name]) => health[name]);
  const reason = (metric) => PLAIN_REASONS[metric.reason] ?? metric.reason;
  if (metrics.every((metric) => metric.value === null) && new Set(metrics.map((metric) => metric.reason)).size === 1) {
    return `Not known yet, as ${reason(metrics[0])}.`;
  }
  const shown = (name) => healthValue(brief, HEALTH.find(([found]) => found === name)[3], health[name].value);
  const {f1, recall, fairness_gap: gap} = health;
  return [
    recall.value === null
      ? `How many surges it catches is not known yet, as ${reason(recall)}.`
      : `Over the last 30 days it caught ${caughtText(recall.value)}.`,
    f1.value === null
      ? "Its overall score, counting surges caught and false alarms together, is not known yet, as "
        + `${reason(f1)}.`
      : `Counting surges caught and false alarms together, it scores ${shown("f1")} out of 1, where 1 means every `
        + "surge caught with no false alarm.",
    gap.value === null
      ? "Whether it catches surges as often in higher-poverty neighborhoods as in lower-poverty ones is not known "
        + `yet, as ${reason(gap)}.`
      : `The share of surges it caught differs by ${shown("fairness_gap")} between higher- and lower-poverty `
        + "neighborhoods, where 0 means no difference.",
  ].join(" ");
}

// A JSON file: {ok: true, body} or {ok: false, kind, detail}, kind as for a forecast: "missing" (404), "server"
// (another error), "network" (no answer) or "malformed" (not JSON).
async function fetchJson(path, fetchImpl) {
  let response;
  try {
    response = await fetchImpl(path, {headers: {Accept: "application/json"}});
  } catch {
    return {ok: false, kind: "network", detail: ""};
  }
  if (response.status === 404) return {ok: false, kind: "missing", detail: ""};
  if (!response.ok) return {ok: false, kind: "server", detail: `error ${response.status}`};
  try {
    return {ok: true, body: await response.json()};
  } catch {
    return {ok: false, kind: "malformed", detail: "the answer is not JSON"};
  }
}

// One date's brief: {ok: true, brief} or {ok: false, kind, detail}; "malformed" also for a brief the page cannot
// trust.
export async function loadBrief(date, {fetchImpl = globalThis.fetch} = {}) {
  const answer = await fetchJson(briefPath(date), fetchImpl);
  if (!answer.ok) return answer;
  const problem = briefProblem(answer.body, date);
  return problem ? {ok: false, kind: "malformed", detail: problem} : {ok: true, brief: answer.body};
}

// The empty view's title and text when a date's brief cannot be shown.
export function briefFailure(kind, date, detail = "") {
  if (kind === "missing") {
    const text = date < FIRST_BRIEF
      ? `The agent's briefs start with the forecast for ${dateLabel(FIRST_BRIEF)}.`
      : "The agent writes a brief after each evening's forecast. None is stored for this one yet: it may still be on "
        + "its way, or the critic did not pass it.";
    return {title: `No brief for ${dateLabel(date)}`, text};
  }
  if (kind === "malformed") return {title: "This brief cannot be shown", text: `${capitalize(detail)}.`};
  const answer = kind === "server" ? `The service answered with ${detail}. ` : "The service could not be reached. ";
  return {title: "The brief could not be loaded", text: `${answer}Try again in a few minutes.`};
}

// Model health: the model's numbers as each evening's brief copied them from the monitor workflow's latest check
// (docs/contracts/agent-brief.md, model_health; docs/contracts/monitoring-output.md): the F1 score and surges caught
// over the 30-day window, and the fairness gap over the same 30 days (Agents/config/brief.csv, monitoring_window).
// brt-web serves the briefs; it reads nothing outside forecasts/, so not the monitoring files themselves (ADR-038
// decision 4).

// The most evenings the Model health and History views ask for, so one visit reads a few dozen small files.
export const EVENINGS = 30;

// A missing number's reason in a table cell's few words.
const SHORT_REASONS = {"no data": "No check yet", "insufficient data": "Too few surges", "undefined": "Not defined"};

// The dates from `first` to tomorrow on the Boston calendar, newest first, at most EVENINGS of them.
function evenings(first, now) {
  const dates = [];
  for (let date = bostonTomorrow(now); date >= first && dates.length < EVENINGS; date = addDays(date, -1)) {
    dates.push(date);
  }
  return dates;
}

// The briefs to look for, newest first: the last 30 evenings since the first brief.
export function healthDates(now = new Date()) {
  return evenings(FIRST_BRIEF, now);
}

// The briefs of `dates`, newest first: {ok: true, briefs, failed}, failed the count of dates whose brief could not
// be read or shown for another reason than a missing file; or {ok: false, kind, detail} when none can be shown:
// "missing" when no date has one, else the first failure's kind.
export async function loadHealthBriefs(dates, {fetchImpl = globalThis.fetch} = {}) {
  const answers = await Promise.all(dates.map((date) => loadBrief(date, {fetchImpl})));
  const briefs = answers.filter((answer) => answer.ok).map((answer) => answer.brief);
  const failed = answers.filter((answer) => !answer.ok && answer.kind !== "missing");
  if (briefs.length > 0) return {ok: true, briefs, failed: failed.length};
  if (failed.length > 0) return {ok: false, kind: failed[0].kind, detail: failed[0].detail};
  return {ok: false, kind: "missing", detail: ""};
}

// "From the brief for Monday, December 7, 2026 · Model version 1 · Data c2a77b5fa80e".
export function healthMeta(brief) {
  return `From the brief for ${dateLabel(brief.forecast_date)} · Model version ${brief.model_version} · Data `
    + `${shortData(brief.data_version)}`;
}

// One row a brief, for the evening-by-evening table: its forecast date and a link to that brief, each number as
// the brief's text shows it or why it has none, and the model version.
export function healthRows(briefs) {
  return briefs.map((brief) => ({
    date: brief.forecast_date, label: CARD_DAY.format(utc(brief.forecast_date)),
    href: `?date=${brief.forecast_date}#brief`, model: String(brief.model_version),
    cells: HEALTH.map(([name, , , field]) => {
      const {value, reason} = brief.model_health[name];
      if (value === null) return {text: SHORT_REASONS[reason] ?? reason, measured: false};
      return {text: healthValue(brief, field, value), measured: true};
    }),
  }));
}

// The empty view's title and text when no brief can be shown.
export function healthFailure(kind, detail = "") {
  if (kind === "missing") {
    return {
      title: "No model health to show yet",
      text: "The model's numbers come with each evening's brief, and none of the last evenings has one stored yet. "
        + "The agent writes a brief after each evening's forecast.",
    };
  }
  if (kind === "malformed") return {title: "The model health cannot be shown", text: `${capitalize(detail)}.`};
  const answer = kind === "server" ? `The service answered with ${detail}. ` : "The service could not be reached. ";
  return {title: "The model health could not be loaded", text: `${answer}Try again in a few minutes.`};
}

// History: the city's storm-related 311 requests a day since 2016 and the neighborhoods in surge, from the history
// file the evening run writes each evening from its final labels (docs/contracts/history-file.md, history/v1: rule
// sd_k2_m5; snow and ice plus tree requests; the usual level is the sum of the two baseline means), which brt-web
// serves at /history; and the evening forecasts published so far.

export const HISTORY_PATH = "history";
// The first forecast the evening run published (#162).
export const FIRST_LIVE = "2026-12-05";
export const RANGES = [["12m", "12 months"], ["5y", "5 years"], ["all", "All"]];
// The heatmap's steps: the lower bound of each, after "none" (0). styles.css colors them.
export const HEAT_STEPS = [1, 5, 10, 20, 30];
export const HEAT_LEGEND = ["None", "1 to 4", "5 to 9", "10 to 19", "20 to 29", "30 or more"];
const COLUMNS = ["date", "requests", "usual", "surge_units"];
const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
const GROUPED = new Intl.NumberFormat("en-US");
const DAY_YEAR = new Intl.DateTimeFormat("en-US", {timeZone: "UTC", month: "short", day: "numeric", year: "numeric"});
const CARD_DAY = new Intl.DateTimeFormat("en-US", {timeZone: "UTC", weekday: "short", month: "short", day: "numeric"});
const TOP_DAY = new Intl.DateTimeFormat("en-US", {
  timeZone: "UTC", weekday: "short", month: "short", day: "numeric", year: "numeric",
});
const utc = (date) => new Date(`${date}T00:00:00Z`);
export const grouped = (value) => GROUPED.format(value);

// The neighborhoods of a history file, in its surge_days order (sorted by name).
export const historyUnits = (doc) => doc.surge_days.map((entry) => entry.unit);

// Why a history file cannot be shown, or "" when it can: one row a day from first to last, each
// [date, requests, usual, surge_units], and each neighborhood's surge days a year, which add up to the days'.
export function historyProblem(doc) {
  if (!isObject(doc)) return "the answer is not an object";
  if (doc.contract !== "history/v1") return `the contract is ${JSON.stringify(doc.contract)}, not history/v1`;
  if (!isDay(doc.as_of) || typeof doc.data_version !== "string") return "as_of or data_version is missing";
  if (!Array.isArray(doc.surge_days) || doc.surge_days.length === 0
    || !doc.surge_days.every((entry) => isObject(entry) && typeof entry.unit === "string")) {
    return "the neighborhoods are missing";
  }
  const units = historyUnits(doc);
  if (JSON.stringify(doc.columns) !== JSON.stringify(COLUMNS)) {
    return "the columns are not date, requests, usual and surge_units";
  }
  const isRow = (row) => Array.isArray(row) && row.length === 4 && isDay(row[0]) && isCount(row[1])
    && isNumber(row[2]) && row[2] >= 0 && isCount(row[3]) && row[3] <= units.length;
  if (!Array.isArray(doc.days) || doc.days.length === 0 || !doc.days.every(isRow)) {
    return "a day is not [date, requests, usual, surge_units]";
  }
  if (!doc.days.every((row, index) => index === 0 || row[0] === addDays(doc.days[index - 1][0], 1))) {
    return "the days are not one a day, in order";
  }
  if (doc.first !== doc.days[0][0] || doc.last !== doc.days.at(-1)[0]) {
    return "first and last are not the first and last days";
  }
  const [from, to] = [doc.first, doc.last].map((date) => Number(date.slice(0, 4)));
  const years = Array.from({length: to - from + 1}, (_, index) => from + index);
  if (JSON.stringify(doc.years) !== JSON.stringify(years)) return "the years are not the days' years";
  if (!doc.surge_days.every(({by_year: counts}) => Array.isArray(counts) && counts.length === years.length
    && counts.every(isCount))) {
    return "the surge days are not one count a year for each neighborhood";
  }
  const sums = years.map(() => 0);
  for (const [date, , , surge] of doc.days) sums[Number(date.slice(0, 4)) - from] += surge;
  if (!years.every((_, index) => doc.surge_days.reduce((sum, entry) => sum + entry.by_year[index], 0) === sums[index])) {
    return "the surge days a year do not add up to the days'";
  }
  return "";
}

// The history file: {ok: true, history} or {ok: false, kind, detail}.
export async function loadHistory({fetchImpl = globalThis.fetch} = {}) {
  const answer = await fetchJson(HISTORY_PATH, fetchImpl);
  if (!answer.ok) return answer;
  const problem = historyProblem(answer.body);
  return problem ? {ok: false, kind: "malformed", detail: problem} : {ok: true, history: answer.body};
}

// The empty view's title and text when the history cannot be shown. Missing: before the first evening run that
// writes the file.
export function historyFailure(kind, detail = "") {
  if (kind === "missing") {
    return {
      title: "No history to show yet",
      text: "The evening run writes the history from its final labels each evening. It appears here after the next one.",
    };
  }
  if (kind === "malformed") return {title: "The history cannot be shown", text: `${capitalize(detail)}.`};
  const answer = kind === "server" ? `The service answered with ${detail}. ` : "The service could not be reached. ";
  return {title: "The history could not be loaded", text: `${answer}Try again in a few minutes.`};
}

// "From Jan 6, 2016 to Dec 4, 2026 · Updated the evening of Dec 7, 2026 · Data 8d75704b4e30": the last day is the
// newest with final labels, two days or more before the evening that wrote the file.
export function historyMeta(doc) {
  return `From ${DAY_YEAR.format(utc(doc.first))} to ${DAY_YEAR.format(utc(doc.last))} · Updated the evening of `
    + `${DAY_YEAR.format(utc(doc.as_of))} · Data ${shortData(doc.data_version)}`;
}

// The first day a range shows: the day after the same date 12 months or 5 years before the last day, or the first
// day for all.
export function rangeStart(doc, range) {
  if (range === "all") return doc.first;
  const [year, month, day] = doc.last.split("-").map(Number);
  const back = new Date(Date.UTC(year - (range === "12m" ? 1 : 5), month - 1, day)).toISOString().slice(0, 10);
  const start = addDays(back, 1);
  return start > doc.first ? start : doc.first;
}

export function rangeRows(doc, range) {
  const start = rangeStart(doc, range);
  return doc.days.filter(([date]) => date >= start);
}

// "Oct 26, 2025 to Oct 25, 2026", for the chart's name and the biggest days' title.
export function rangeText(rows) {
  return `${DAY_YEAR.format(utc(rows[0][0]))} to ${DAY_YEAR.format(utc(rows.at(-1)[0]))}`;
}

// Round ticks from 0 to just past the largest value, in 3 to 5 steps: 2,577 gives 0, 1,000, 2,000 and 3,000.
export function yTicks(max) {
  const rough = Math.max(max, 4) / 4;
  const power = 10 ** Math.floor(Math.log10(rough));
  const step = [1, 2, 2.5, 5, 10].map((factor) => factor * power).find((size) => size >= rough);
  const top = Math.max(step, Math.ceil(max / step) * step);
  return Array.from({length: Math.round(top / step) + 1}, (_, index) => index * step);
}

// The x axis's labels: each month's first day over 12 months, each year's first day otherwise; January shows its
// year.
export function xTicks(rows, range) {
  const ticks = [];
  rows.forEach(([date], index) => {
    const [year, month, day] = date.split("-");
    if (day !== "01" || (range !== "12m" && month !== "01")) return;
    ticks.push({index, label: month === "01" ? year : MONTHS[Number(month) - 1]});
  });
  return ticks;
}

// The hover card for one day: its date, then each value before its words.
export function dayTip([date, requests, usual, surge], units) {
  return {
    date: dateLabel(date),
    lines: [
      {key: "requests", value: grouped(requests), words: requests === 1 ? "storm request" : "storm requests"},
      {key: "usual", value: grouped(Math.round(usual)), words: "usual for the time of year"},
      {key: "surge", value: `${surge} of ${units}`, words: "neighborhoods in surge"},
    ],
  };
}

// How many times the usual level a day's requests were: 47.2 is "47×", 2.27 "2.3×".
export function timesText(ratio) {
  return `${ratio >= 10 ? Math.round(ratio) : ratio.toFixed(1)}×`;
}

// The days with the most neighborhoods in surge; on a tie, more requests first, then the earlier day. Days with no
// surge are left out. A day reads "Tue, Jan 27, 2026", short enough for a phone's table.
export function topDays(rows, units, count = 10) {
  return rows.filter((row) => row[3] > 0)
    .sort((a, b) => b[3] - a[3] || b[1] - a[1] || (a[0] < b[0] ? -1 : 1))
    .slice(0, count)
    .map(([date, requests, usual, surge]) => ({
      date, label: TOP_DAY.format(utc(date)), surge: `${surge} of ${units}`, requests: grouped(requests),
      times: usual > 0 ? timesText(requests / usual) : "",
    }));
}

// A count's heatmap step: 0 for none, then 1 to 5 by HEAT_STEPS.
export function heatStep(count) {
  return HEAT_STEPS.filter((low) => count >= low).length;
}

// Surge days a year for each neighborhood, with each row's total, and the partial first and last years.
export function heatmapView(doc) {
  const [first, last] = [dayText(doc.first), dayText(doc.last)];
  return {
    years: doc.years.map(String),
    rows: doc.surge_days.map(({unit, by_year: counts}) => ({
      unit, total: counts.reduce((sum, value) => sum + value, 0),
      cells: counts.map((value, index) => ({year: doc.years[index], value, step: heatStep(value)})),
    })),
    note: doc.years.length === 1 ? `${doc.years[0]} from ${first} to ${last}.`
      : `${doc.years[0]} from ${first}; ${doc.years.at(-1)} to ${last}.`,
  };
}

// The evening forecasts to look for, newest first: the last 30 evenings since the first one the evening run
// published, to tomorrow on the Boston calendar.
export function liveDates(now = new Date()) {
  return evenings(FIRST_LIVE, now);
}

// One forecast as a card: its date, how many neighborhoods were flagged, the highest chance, and its map link.
export function forecastCard(forecast) {
  const [top] = forecast.rows;
  return {
    date: forecast.date, title: CARD_DAY.format(utc(forecast.date)), flagged: String(forecast.flagged),
    unit: forecast.flagged === 1 ? "neighborhood flagged" : "neighborhoods flagged",
    top: `Highest chance: ${top.unit}, ${top.text}`, href: `?date=${forecast.date}#map`,
  };
}

// Home's latest-forecast card, from the map's "forecast:render" detail: the forecast the map shows, which until the
// evening run publishes tomorrow's is today's, with the map's note saying so. Without a forecast, the map's own
// reason. A falsy detail means the map has not answered yet. The card's link is #map: the map already shows it.
export function homeCard(detail) {
  if (!detail) return {state: "loading"};
  const {forecast} = detail;
  if (!forecast) return {state: "failed", title: failureTitle(detail.kind), text: detail.message ?? ""};
  return {
    state: "ready", title: forecastLine(forecast.date), count: heroCount(forecast), unit: "neighborhoods flagged",
    line: resultLine(forecast, 96), note: detail.notice ?? "",
  };
}

// Research (future work): the "ask the neighbors" experiment of 2026-12-06, run on one laptop and not part of the
// forecast. Every version trained on 2015 to 2023, 2024 picked among them as it picks the real model, and the test
// days scored each once. research.json, beside the page, is a fixed copy of the experiment's own results; nothing
// here recomputes a score, so the page shows what the experiment's report shows. The experiment's code stays
// outside the repository: it needs PyTorch, which no image here has.

export const RESEARCH_PATH = "research.json";
// Two training runs of one network differ by up to about 0.02 in test PR-AUC (the file's seed_spread), so a
// difference under 0.02 is about the same; 0.02 to 0.05 is a small one, 0.05 or more a clear one.
export const RESEARCH_NEAR = 0.02;
export const RESEARCH_FAR = 0.05;
// The map's two comparisons, each one version against another, by their keys in the file: the network with both
// kinds of links against today's model, and the same network against itself with no links.
export const RESEARCH_COMPARES = {
  model: {label: "Network vs today's model", mine: "network", other: "reference",
    better: "Network better", worse: "Today's model better"},
  links: {label: "With neighbors vs without", mine: "network", other: "no_links",
    better: "Neighbors helped", worse: "Neighbors hurt"},
};
export const RESEARCH_FAMILIES = [
  ["today", "Today's model"], ["lightgbm", "LightGBM + neighbor inputs"], ["network", "Network"],
];
// The two kinds of links, as the experiment made them (brt-neighbors/graph.py).
export const RESEARCH_LINKS = {
  border: {name: "Border links", about: "Two neighborhoods that share a boundary line."},
  alike: {name: "Look-alike links", about: "Neighborhoods whose daily storm requests rose and fell together in "
    + "2015 to 2023: each one's 3 closest matches with a correlation of 0.5 or more, linked both ways."},
};
const RESEARCH_KEYS = ["reference", "network", "no_links"];
const fixed3 = (value) => value.toFixed(3);
const signed3 = (value) => `${value < 0 ? "−" : "+"}${Math.abs(value).toFixed(3)}`;
const isScore = (value) => value === null || (isNumber(value) && value >= 0 && value <= 1);

function median(values) {
  if (values.length === 0) return null;
  const sorted = [...values].sort((a, b) => a - b);
  const middle = Math.floor(sorted.length / 2);
  return sorted.length % 2 ? sorted[middle] : (sorted[middle - 1] + sorted[middle]) / 2;
}

// Why the research file cannot be shown, or "" when it can.
export function researchProblem(doc) {
  if (!isObject(doc)) return "the answer is not an object";
  if (!isObject(doc.run) || !isDay(doc.run.date) || typeof doc.run.data_version !== "string"
    || typeof doc.run.machine !== "string" || !isCount(doc.run.seeds)) {
    return "it does not say where and when it ran";
  }
  if (!isObject(doc.periods) || !["train", "pick", "test"].every((key) => typeof doc.periods[key] === "string")) {
    return "it does not name its periods";
  }
  if (!Array.isArray(doc.versions) || doc.versions.length === 0) return "it lists no versions";
  const families = RESEARCH_FAMILIES.map(([family]) => family);
  for (const version of doc.versions) {
    if (!isObject(version) || typeof version.id !== "string" || typeof version.name !== "string"
      || !families.includes(version.family)) {
      return "a version has no id, name or family";
    }
    if (!["pick_pr_auc", "test_pr_auc", "pick_f1", "test_f1", "fairness_gap"].every((key) => isNumber(version[key])
      && isScore(version[key]))) {
      return `version ${version.id} lacks a score`;
    }
  }
  const ids = doc.versions.map((version) => version.id);
  if (new Set(ids).size !== ids.length) return "a version appears twice";
  for (const key of RESEARCH_KEYS) {
    if (!ids.includes(doc[key])) return `its ${key.replace("_", " ")} version is not among the versions`;
  }
  const {baseline} = doc;
  if (!isObject(baseline) || typeof baseline.name !== "string"
    || !["pick_pr_auc", "test_pr_auc"].every((key) => isNumber(baseline[key]) && isScore(baseline[key]))) {
    return "the baseline has no name or score";
  }
  if (!Array.isArray(doc.units) || doc.units.length === 0) return "it lists no neighborhoods";
  for (const row of doc.units) {
    if (!isObject(row) || typeof row.unit !== "string" || !isCount(row.test_surges)) {
      return "a neighborhood has no name or surge count";
    }
    if (!isObject(row.pr_auc) || !ids.every((id) => id in row.pr_auc && isScore(row.pr_auc[id]))) {
      return `${row.unit} lacks a score for a version`;
    }
  }
  const names = new Set(doc.units.map((row) => row.unit));
  const {graph} = doc;
  if (!isObject(graph) || !Object.keys(RESEARCH_LINKS).every((kind) => Array.isArray(graph[kind])
    && graph[kind].every((pair) => Array.isArray(pair) && pair.length === 2 && pair[0] !== pair[1]
      && pair.every((unit) => names.has(unit))))) {
    return "a link does not join two of its neighborhoods";
  }
  if (!isCount(doc.min_test_surges) || !isNumber(doc.seed_spread) || doc.seed_spread < 0) {
    return "it has no surge floor or spread between training runs";
  }
  return "";
}

// The research file: {ok: true, research} or {ok: false, kind, detail}.
export async function loadResearch({fetchImpl = globalThis.fetch} = {}) {
  const answer = await fetchJson(RESEARCH_PATH, fetchImpl);
  if (!answer.ok) return answer;
  const problem = researchProblem(answer.body);
  return problem ? {ok: false, kind: "malformed", detail: problem} : {ok: true, research: answer.body};
}

// The empty view's title and text when the research results cannot be shown.
export function researchFailure(kind, detail = "") {
  if (kind === "missing") {
    return {title: "No research results to show", text: "The page's copy of the experiment's results is missing."};
  }
  if (kind === "malformed") return {title: "The research results cannot be shown", text: `${capitalize(detail)}.`};
  const answer = kind === "server" ? `The service answered with ${detail}. ` : "The service could not be reached. ";
  return {title: "The research results could not be loaded", text: `${answer}Try again in a few minutes.`};
}

export function researchVersion(doc, id) {
  return doc.versions.find((version) => version.id === id);
}

// A difference in test PR-AUC as the map's class: 2 and 1 a clear and a small gain, 0 about the same, -1 and -2 a
// small and a clear loss; null when there is no difference to class.
export function researchClass(value) {
  if (!isNumber(value)) return null;
  if (value >= RESEARCH_FAR) return 2;
  if (value >= RESEARCH_NEAR) return 1;
  if (value > -RESEARCH_NEAR) return 0;
  return value > -RESEARCH_FAR ? -1 : -2;
}

// Each neighborhood's two test PR-AUCs in a comparison and their difference. A neighborhood with fewer than
// min_test_surges surge days on the test days is not scored (Harbor Islands has none).
export function researchUnits(doc, compare) {
  const {mine, other} = RESEARCH_COMPARES[compare];
  return doc.units.map((row) => {
    const a = row.pr_auc[doc[mine]];
    const b = row.pr_auc[doc[other]];
    const scored = row.test_surges >= doc.min_test_surges && a !== null && b !== null;
    const diff = scored ? a - b : null;
    return {unit: row.unit, surges: row.test_surges, mine: a, other: b, diff, cls: researchClass(diff)};
  });
}

// How the scored neighborhoods split: up (0.02 or more better), about the same, down, any gain at all, and the
// median difference.
export function researchCount(doc, compare) {
  const diffs = researchUnits(doc, compare).filter((row) => row.diff !== null).map((row) => row.diff);
  return {
    of: diffs.length, up: diffs.filter((diff) => diff >= RESEARCH_NEAR).length,
    same: diffs.filter((diff) => Math.abs(diff) < RESEARCH_NEAR).length,
    down: diffs.filter((diff) => diff <= -RESEARCH_NEAR).length, better: diffs.filter((diff) => diff > 0).length,
    median: median(diffs),
  };
}

// The map's legend for a comparison: the five classes, best first, then the neighborhoods not scored, each with
// how many neighborhoods it holds.
export function researchLegend(doc, compare) {
  const words = RESEARCH_COMPARES[compare];
  const units = researchUnits(doc, compare);
  const count = (cls) => units.filter((row) => row.cls === cls).length;
  return [
    [2, `${words.better} by 0.05 or more`], [1, `${words.better} by 0.02 to 0.05`],
    [0, "About the same, within 0.02"], [-1, `${words.worse} by 0.02 to 0.05`],
    [-2, `${words.worse} by 0.05 or more`],
    [null, `Fewer than ${doc.min_test_surges} surge days to score`],
  ].map(([cls, label]) => ({cls, label, count: count(cls)}));
}

// A neighborhood's links, each kind's other ends in name order.
export function researchNeighbors(doc, unit) {
  const ends = (pairs) => pairs.filter((pair) => pair.includes(unit)).map(([a, b]) => (a === unit ? b : a)).sort();
  return {border: ends(doc.graph.border), alike: ends(doc.graph.alike)};
}

// One neighborhood in a comparison, for the map's hover: its class in words, the two scores and the difference,
// its surge days and its links.
export function researchCard(doc, unit, compare) {
  const row = researchUnits(doc, compare).find((item) => item.unit === unit);
  if (!row) return null;
  const {mine, other} = RESEARCH_COMPARES[compare];
  const scored = row.diff !== null;
  return {
    unit, cls: row.cls, scored,
    words: researchLegend(doc, compare).find((item) => item.cls === row.cls).label,
    scores: scored ? [[researchVersion(doc, doc[mine]).name, fixed3(row.mine)],
      [researchVersion(doc, doc[other]).name, fixed3(row.other)], ["Difference", signed3(row.diff)]] : [],
    surges: `${row.surges} surge ${row.surges === 1 ? "day" : "days"} on the test days`,
    ...researchNeighbors(doc, unit),
  };
}

// The table under the map: every neighborhood, the largest gain first and the ones not scored last.
export function researchRows(doc, compare) {
  return researchUnits(doc, compare)
    .sort((a, b) => (a.diff === null) - (b.diff === null) || (b.diff ?? 0) - (a.diff ?? 0) || a.unit.localeCompare(b.unit))
    .map((row) => ({
      unit: row.unit, cls: row.cls, surges: String(row.surges),
      mine: row.mine === null ? "" : fixed3(row.mine), other: row.other === null ? "" : fixed3(row.other),
      diff: row.diff === null ? "Not scored" : signed3(row.diff),
    }));
}

// A comparison as one number: how many neighborhoods gained 0.02 or more, and how the rest split, with the median.
export function researchSplit(doc, compare) {
  const count = researchCount(doc, compare);
  return {
    title: RESEARCH_COMPARES[compare].label, value: `${count.up} of ${count.of}`,
    detail: `neighborhoods up by ${RESEARCH_NEAR} or more in PR-AUC; ${count.same} about the same, `
      + `${count.down === 0 ? "none" : count.down} down`,
    median: count.median === null ? "" : `Median difference ${signed3(count.median)}`,
  };
}

// The note under the chart of every version: the baseline, off its scale, and how much training runs differ.
export function researchBaselineNote(doc) {
  return `The ${doc.baseline.name.toLowerCase()}, the simple forecast every model must beat, scores `
    + `${fixed3(doc.baseline.pick_pr_auc)} on ${doc.periods.pick} and ${fixed3(doc.baseline.test_pr_auc)} on the test `
    + `days, off this scale. Two training runs of one network differ by up to ${fixed3(doc.seed_spread)} on the test days.`;
}

// The four numbers at the top of the view. Each line is chosen by the numbers, so other results cannot print a
// claim the file does not hold.
export function researchTiles(doc) {
  const network = researchVersion(doc, doc.network);
  const today = researchVersion(doc, doc.reference);
  const gain = network.pick_pr_auc - today.pick_pr_auc;
  const pick = gain >= 0.01 ? "Better" : gain <= -0.01 ? "Worse" : "No gain";
  return [
    researchSplit(doc, "model"),
    {title: "PR-AUC on the test days", value: fixed3(network.test_pr_auc),
      detail: `the network, against ${fixed3(today.test_pr_auc)} for today's model; higher is better`},
    researchSplit(doc, "links"),
    {title: `On ${doc.periods.pick}, which picks the model`, value: pick,
      detail: `PR-AUC ${fixed3(network.pick_pr_auc)} against ${fixed3(today.pick_pr_auc)}`
        + (pick === "Better" ? "" : ", so the forecast keeps today's model")},
  ];
}

// The view's one-line answer, chosen by the numbers.
export function researchVerdict(doc) {
  const network = researchVersion(doc, doc.network);
  const today = researchVersion(doc, doc.reference);
  const test = network.test_pr_auc - today.test_pr_auc >= RESEARCH_NEAR;
  const pick = network.pick_pr_auc - today.pick_pr_auc >= 0.01;
  if (test && !pick) {
    return `Promising, not proven: the network did better on the test days, but not on ${doc.periods.pick}, the year `
      + "that picks the model.";
  }
  if (test) return `The network did better on ${doc.periods.pick} and on the test days.`;
  return "The network did not do clearly better than today's model.";
}

// The chart of every version: today's model first, then the LightGBM versions and the networks, each with its
// PR-AUC on 2024 and on the test days. The two panels span the same width of PR-AUC, so a gap looks as large in
// either; each is centered on its own values, with ticks every 0.02.
export function researchDots(doc) {
  const order = Object.fromEntries(RESEARCH_FAMILIES.map(([family], index) => [family, index]));
  const names = Object.fromEntries(RESEARCH_FAMILIES);
  const rows = doc.versions.map((version, index) => ({version, index}))
    .sort((a, b) => order[a.version.family] - order[b.version.family] || a.index - b.index)
    .map(({version}) => ({
      id: version.id, name: version.name, family: version.family, familyName: names[version.family],
      pick: version.pick_pr_auc, test: version.test_pr_auc,
      tip: [`${doc.periods.pick}: PR-AUC ${fixed3(version.pick_pr_auc)}, F1 ${fixed3(version.pick_f1)}`,
        `Test days: PR-AUC ${fixed3(version.test_pr_auc)}, F1 ${fixed3(version.test_f1)}`],
    }));
  // In hundredths, so the ticks stay exact: a span at least two steps wider than the widest panel's values, so the
  // step its start is rounded down by never pushes a value off either end.
  const step = 2;
  const hundredths = (value) => Math.round(value * 1e8) / 1e6;
  const extent = (key) => [Math.min(...rows.map((row) => hundredths(row[key]))),
    Math.max(...rows.map((row) => hundredths(row[key])))];
  const span = Math.ceil((Math.max(...["pick", "test"].map((key) => extent(key)[1] - extent(key)[0])) + 2 * step) / step)
    * step;
  const today = researchVersion(doc, doc.reference);
  const panel = (key, title) => {
    const [low, high] = extent(key);
    const from = Math.floor(((low + high) / 2 - span / 2) / step) * step;
    const ticks = Array.from({length: span / step + 1}, (_, index) => (from + index * step) / 100);
    return {key, title, low: from / 100, high: (from + span) / 100, ticks, reference: today[`${key}_pr_auc`]};
  };
  return {
    rows,
    panels: [panel("pick", `${doc.periods.pick}: picks the model`), panel("test", "Test days: scored once")],
  };
}

// The table under the chart: each version's scores and its fairness gap (recall between the poverty groups on
// 2024; the project's limit is 0.15).
export function researchVersionRows(doc) {
  return researchDots(doc).rows.map(({id, name}) => {
    const version = researchVersion(doc, id);
    return {name, cells: [version.pick_pr_auc, version.test_pr_auc, version.pick_f1, version.test_f1,
      version.fairness_gap].map(fixed3)};
  });
}

// What the results mean, in plain words. Each sentence is chosen by the numbers.
export function researchTakeaways(doc) {
  const network = researchVersion(doc, doc.network);
  const today = researchVersion(doc, doc.reference);
  const alone = researchVersion(doc, doc.no_links);
  const model = researchCount(doc, "model");
  const links = researchCount(doc, "links");
  const lightgbm = doc.versions.filter((version) => version.family === "lightgbm").map((version) => version.test_pr_auc);
  const out = [];
  out.push(network.test_pr_auc > today.test_pr_auc
    ? `On the test days (${doc.periods.test}) the network ranked surge days better than today's model: PR-AUC `
      + `${fixed3(network.test_pr_auc)} against ${fixed3(today.test_pr_auc)}, up by ${RESEARCH_NEAR} or more in `
      + `${model.up} of ${model.of} neighborhoods.`
    : `On the test days (${doc.periods.test}) the network did not rank surge days better than today's model: PR-AUC `
      + `${fixed3(network.test_pr_auc)} against ${fixed3(today.test_pr_auc)}.`);
  if (links.of > 0 && alone.test_pr_auc > today.test_pr_auc
    && network.test_pr_auc - alone.test_pr_auc < RESEARCH_NEAR) {
    out.push(`Most of that comes from the network itself, not the map: with no links it already reaches `
      + `${fixed3(alone.test_pr_auc)}. Adding the links changed ${links.same} of ${links.of} neighborhoods by less `
      + `than ${RESEARCH_NEAR}, and their median gain, ${signed3(links.median)}, is `
      + (Math.abs(links.median) < doc.seed_spread ? "smaller" : "larger")
      + ` than the gap between two training runs of one network (up to ${fixed3(doc.seed_spread)}).`);
  } else if (links.of > 0) {
    out.push(`The neighbor links moved ${links.up} of ${links.of} neighborhoods up by ${RESEARCH_NEAR} or more, with a `
      + `median gain of ${signed3(links.median)}.`);
  }
  if (lightgbm.length > 0 && Math.max(...lightgbm) < today.test_pr_auc) {
    const [low, high] = [Math.min(...lightgbm), Math.max(...lightgbm)].map(fixed3);
    out.push(`Neighbor inputs did not help LightGBM: ${lightgbm.length === 1 ? "its version" : "its versions"} with `
      + `them scored ${low === high ? low : `${low} to ${high}`} on the test days, against `
      + `${fixed3(today.test_pr_auc)} without.`);
  }
  out.push(network.pick_pr_auc - today.pick_pr_auc >= 0.01
    ? `On ${doc.periods.pick}, the year that picks the model, the network also did better: PR-AUC `
      + `${fixed3(network.pick_pr_auc)} against ${fixed3(today.pick_pr_auc)}.`
    : `On ${doc.periods.pick}, the year that picks the model, the network did not do better: PR-AUC `
      + `${fixed3(network.pick_pr_auc)} against ${fixed3(today.pick_pr_auc)}. So the forecast keeps today's model.`);
  out.push("A likely reason the map adds so little, not tested here: a storm reaches the whole city at once.");
  out.push("Next, as future work: run the network beside today's model on the live evening forecasts. Using it "
    + "would be a team decision.");
  return out;
}

// The line under the view: where, when and on which data the experiment ran.
export function researchMeta(doc) {
  return `Run on ${doc.run.machine} on ${DAY_YEAR.format(utc(doc.run.date))} · data version `
    + `${shortData(doc.run.data_version).slice(0, 8)} · networks averaged over ${doc.run.seeds} training runs · `
    + `trained on ${doc.periods.train}, picked on ${doc.periods.pick}, scored once on ${doc.periods.test}.`;
}
