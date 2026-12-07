// The forecast map page's data rules (#172): loading GET /forecasts/{date}, checking the rows, the color
// levels, and every date and number the page prints. No DOM and no map library here, so Node's test runner
// checks all of it (Frontend/tests); map.mjs draws what these functions return. The rows follow the forecast
// file contract (docs/contracts/forecast-file.md): a JSON array of 24 rows, one per neighborhood.

export const TIME_ZONE = "America/New_York";
const EVENING_RUN = "6:05 PM Boston time"; // daily_pipeline's 18:05 America/New_York schedule (ADR-041)
const DATE = /^[0-9]{4}-[0-9]{2}-[0-9]{2}$/;
const UTC_TIME = /^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$/;
// Values every row of a file shares (the contract's Rules). The page prints each once, so the rows must agree.
const SHARED = ["forecast_date", "as_of", "threshold", "model_version", "model_run_id", "data_version", "issued_at_utc"];

// Fill per level, low to flagged: one warm risk ramp, pale peach to muted orange to crimson, light to dark, so
// the levels also differ in lightness and read in grayscale and with any color vision. The middle is muted
// (OKLCH chroma 0.10 at the old orange's lightness) so only Flagged has the strongest color; worst adjacent
// pair 16.2 OKLab delta E under deuteranopia, 16.9 with full color vision. styles.css repeats them as --low,
// --near and --flag. NEUTRAL fills the neighborhoods while no forecast is shown.
export const LEVEL_COLORS = ["#fcd3b4", "#dc9471", "#c0262d"];
export const LEVEL_NAMES = ["Low", "Below flag threshold", "Flagged"];
export const NEUTRAL = "#94a3b8";

function utcDay(date) {
  const [year, month, day] = date.split("-").map(Number);
  const value = new Date(0);
  value.setUTCFullYear(year, month - 1, day);
  return value;
}

// A real calendar date written YYYY-MM-DD, the one form the route accepts.
export function isDate(value) {
  if (typeof value !== "string" || !DATE.test(value)) return false;
  const [year, month, day] = value.split("-").map(Number);
  const parsed = utcDay(value);
  return parsed.getUTCFullYear() === year && parsed.getUTCMonth() === month - 1 && parsed.getUTCDate() === day;
}

export function addDays(date, days) {
  const moved = utcDay(date);
  moved.setUTCDate(moved.getUTCDate() + days);
  return moved.toISOString().slice(0, 10);
}

const BOSTON_DAY = new Intl.DateTimeFormat("en-US", {
  timeZone: TIME_ZONE, year: "numeric", month: "2-digit", day: "2-digit",
});

// Today on the Boston calendar, wherever the viewer is: forecast dates are Boston days.
export function bostonToday(now = new Date()) {
  const part = Object.fromEntries(BOSTON_DAY.formatToParts(now).map(({type, value}) => [type, value]));
  return `${part.year}-${part.month}-${part.day}`;
}

export function bostonTomorrow(now = new Date()) {
  return addDays(bostonToday(now), 1);
}

const LONG_DAY = new Intl.DateTimeFormat("en-US", {
  timeZone: "UTC", weekday: "long", month: "long", day: "numeric", year: "numeric",
});
const ISSUED = new Intl.DateTimeFormat("en-US", {
  timeZone: TIME_ZONE, month: "short", day: "numeric", year: "numeric", hour: "numeric", minute: "2-digit",
  timeZoneName: "short",
});

// "Thursday, November 26, 2026". A calendar date has no time of day, so it is formatted at its UTC midnight.
export function dateLabel(date) {
  return LONG_DAY.format(utcDay(date));
}

// "Nov 25, 2026, 6:41 PM EST". ICU puts a narrow space before PM; a plain one prints the same everywhere.
export function issuedLabel(utcTime) {
  return ISSUED.format(new Date(utcTime)).replace(/ /g, " ");
}

const SHORT_DAY = new Intl.DateTimeFormat("en-US", {timeZone: "UTC", weekday: "long", month: "long", day: "numeric"});
const CONTROL_DAY = new Intl.DateTimeFormat("en-US", {
  timeZone: "UTC", weekday: "short", month: "short", day: "numeric", year: "numeric",
});
const ISSUED_DAY = new Intl.DateTimeFormat("en-US", {
  timeZone: TIME_ZONE, weekday: "long", month: "long", day: "numeric", hour: "numeric", minute: "2-digit",
});

// The summary's first line, "Forecast for Sunday, December 6"; the date control shows the year.
export function forecastLine(date) {
  return `Forecast for ${SHORT_DAY.format(utcDay(date))}`;
}

// The date control's label, "Sun, Dec 6, 2026".
export function dateShort(date) {
  return CONTROL_DAY.format(utcDay(date));
}

function percentNumber(value, digits) {
  return Number((value * 100).toFixed(digits));
}

function percent(value, digits) {
  return `${(value * 100).toFixed(digits)}%`;
}

// The cut-offs (the threshold and half of it) print with one decimal, in the legend and wherever a chance is
// compared with them: 0.0959946834206164 prints 9.6%.
const CUT_DIGITS = 1;

export function cutText(value) {
  return percent(value, CUT_DIGITS);
}

// Whether a printed cut-off is the cut-off itself (0.096 prints 9.6%) or a rounding of it, shown with "≈".
export function cutIsExact(value) {
  return percentNumber(value, CUT_DIGITS) === percentNumber(value, 6);
}

function approx(value) {
  return cutIsExact(value) ? "" : "≈ ";
}

// How a chance is printed, as {text, rule, digits}. Rule 1: the fewest decimals, 1 to 3, that put it on its
// true side of the legend's printed cut-offs, so the fixture's Hyde Park, 0.0958 against 0.096, prints 9.58%,
// not 9.6%. Rule 2, when none can because a cut-off was rounded past the chance: the fewest decimals that put
// it on its true side of the exact cut-offs printed at the same decimals, so 0.0962 against 0.0964 (legend
// ≈ 9.6%) prints 9.62%; the card then names that exact cut-off (exactNote). Four decimals when neither can.
export function chance(probability, threshold) {
  const cuts = [threshold / 2, threshold];
  const sides = (digits, cutDigits) => cuts.every((cut) =>
    (percentNumber(probability, digits) >= percentNumber(cut, cutDigits)) === (probability >= cut));
  for (const digits of [1, 2, 3]) {
    if (sides(digits, CUT_DIGITS)) return {text: percent(probability, digits), rule: 1, digits};
  }
  for (const digits of [1, 2, 3]) {
    if (sides(digits, digits)) return {text: percent(probability, digits), rule: 2, digits};
  }
  return {text: percent(probability, 4), rule: 2, digits: 4};
}

export function probabilityText(probability, threshold) {
  return chance(probability, threshold).text;
}

// The card's note for a chance rule 2 printed, "" for rule 1, whose side the legend already shows. Rounding
// keeps order, so a chance at or over a cut-off always prints at or over its printed value: rule 2 runs only
// for a chance just under a cut-off that one decimal rounded down. The note names that cut-off exactly, at the
// chance's decimals.
export function exactNote(probability, threshold) {
  const {rule, digits} = chance(probability, threshold);
  if (rule !== 2) return "";
  const half = threshold / 2;
  if (probability < half) return `Below ${percent(half, digits)}, half the flag threshold`;
  return `Below the ${percent(threshold, digits)} flag threshold`;
}

// 2 when flagged (prediction 1, so probability >= threshold), 1 from half the threshold, else 0.
export function levelOf(probability, prediction, threshold) {
  if (prediction === 1) return 2;
  return probability >= threshold / 2 ? 1 : 0;
}

// The legend, flagged first: each level's name, its range of chances, and both as one label. "≈" marks a
// threshold the one decimal rounds.
export function legend(threshold) {
  const half = cutText(threshold / 2);
  const line = cutText(threshold);
  return [
    {level: 2, range: `${approx(threshold)}${line} or more`},
    {level: 1, range: `${half} to under ${line}`},
    {level: 0, range: `under ${half}`},
  ].map(({level, range}) => ({
    level, color: LEVEL_COLORS[level], name: LEVEL_NAMES[level], range, label: `${LEVEL_NAMES[level]}: ${range}`,
  }));
}

function between0and1(value) {
  return typeof value === "number" && value >= 0 && value <= 1;
}

// Why the rows cannot be shown, or "" when they can. Strict on purpose: the page prints one date, one
// threshold and one model for every row, and never a flag that disagrees with its probability.
export function rowsProblem(rows, date, units) {
  if (!Array.isArray(rows)) return "the answer is not a list of rows";
  if (rows.length === 0 || rows.length !== units.length) return `${rows.length} rows, not ${units.length}`;
  const seen = new Set();
  for (const row of rows) {
    if (row === null || typeof row !== "object") return "a row is not an object";
    if (!units.includes(row.unit)) return `unknown neighborhood ${JSON.stringify(row.unit)}`;
    if (seen.has(row.unit)) return `${row.unit} appears twice`;
    seen.add(row.unit);
    if (!between0and1(row.probability)) return `${row.unit}: the probability is not between 0 and 1`;
    if (row.prediction !== 0 && row.prediction !== 1) return `${row.unit}: the prediction is not 0 or 1`;
    const differs = SHARED.find((key) => row[key] !== rows[0][key]);
    if (differs) return `the rows disagree on ${differs}`;
  }
  const first = rows[0];
  if (first.forecast_date !== date) return `the rows are for ${JSON.stringify(first.forecast_date)}, not ${date}`;
  if (first.as_of !== addDays(date, -1)) return `as_of is ${JSON.stringify(first.as_of)}, not the evening before`;
  if (!between0and1(first.threshold)) return "the threshold is not between 0 and 1";
  for (const key of ["model_version", "model_run_id", "data_version"]) {
    if (typeof first[key] !== "string" || first[key] === "") return `${key} is missing`;
  }
  if (typeof first.issued_at_utc !== "string" || !UTC_TIME.test(first.issued_at_utc)) {
    return "issued_at_utc is not a UTC time";
  }
  const wrong = rows.find((row) => row.prediction !== (row.probability >= first.threshold ? 1 : 0));
  if (wrong) return `${wrong.unit}: the prediction disagrees with probability >= threshold`;
  return "";
}

// The probability bars' full width: twice the threshold, or the day's highest chance when that is higher, so
// no bar overflows and the threshold tick sits at the middle or to its left.
export function barScale(probabilities, threshold) {
  return Math.max(2 * threshold, ...probabilities) || 1;
}

// Checked rows as the page uses them: highest chance first, names in plain string order on a tie. share is a
// row's bar length and tick the threshold's place on every bar, both from 0 to 1.
export function summarize(rows) {
  const first = rows[0];
  const threshold = first.threshold;
  const scale = barScale(rows.map((row) => row.probability), threshold);
  const units = rows
    .map((row) => {
      const level = levelOf(row.probability, row.prediction, threshold);
      return {
        unit: row.unit,
        probability: row.probability,
        flagged: row.prediction === 1,
        level,
        status: LEVEL_NAMES[level],
        text: probabilityText(row.probability, threshold),
        note: exactNote(row.probability, threshold),
        share: Math.min(1, row.probability / scale),
      };
    })
    .sort((a, b) => b.probability - a.probability || (a.unit < b.unit ? -1 : 1));
  return {
    date: first.forecast_date,
    asOf: first.as_of,
    threshold,
    tick: threshold / scale,
    modelVersion: first.model_version,
    modelRunId: first.model_run_id,
    dataVersion: first.data_version,
    issuedAt: first.issued_at_utc,
    rows: units,
    flagged: units.filter((row) => row.flagged).length,
  };
}

// The result is the headline, on a quiet day too: "0 of 24" as the big number, then "neighborhoods flagged".
export function heroCount(forecast) {
  return `${forecast.flagged} of ${forecast.rows.length}`;
}

export function headline(forecast) {
  return `${heroCount(forecast)} neighborhoods flagged`;
}

// Names as a sentence lists them: "A", "A and B", "A, B and C".
function joinNames(names) {
  return names.length === 1 ? names[0] : `${names.slice(0, -1).join(", ")} and ${names.at(-1)}`;
}

// The flag threshold as a quiet day's line compares the top chance with it: at one decimal, with "about" when
// that rounds it, or, for a chance printed by rule 2, at the chance's own decimals, as the card's note does.
function flagCut(probability, threshold) {
  const {rule, digits} = chance(probability, threshold);
  if (rule === 2) return `the ${percent(threshold, digits)} flag threshold`;
  return cutIsExact(threshold) ? `the ${cutText(threshold)} flag threshold` : `the flag threshold of about ${cutText(threshold)}`;
}

// A quiet day's line: the highest chance, and how it compares with the flag threshold. "East Boston has the
// highest chance, 1.5%, under the flag threshold of about 9.6%." Neighborhoods tied for it share it; past three,
// they are counted.
function quietLine(forecast) {
  const [top] = forecast.rows;
  const tied = forecast.rows.filter((row) => row.probability === top.probability).map((row) => row.unit);
  let who = `${top.unit} has`;
  if (tied.length > 3) who = `${tied.length} neighborhoods share`;
  else if (tied.length > 1) who = `${joinNames(tied)} share`;
  return `${who} the highest chance, ${top.text}, under ${flagCut(top.probability, forecast.threshold)}.`;
}

// The line under the headline. A quiet day: the highest chance against the threshold, which may take two lines.
// A day with flags: the flagged names, highest chance first, at most three and at most `budget` characters (one
// line on a phone), then how many more.
export function resultLine(forecast, budget = 44) {
  const names = forecast.rows.filter((row) => row.flagged).map((row) => row.unit);
  if (names.length === 0) return quietLine(forecast);
  const text = (count) => {
    const rest = names.length - count;
    return rest > 0 ? `${names.slice(0, count).join(", ")} and ${rest} more` : joinNames(names.slice(0, count));
  };
  for (let count = Math.min(3, names.length); count > 1; count -= 1) {
    if (text(count).length <= budget) return text(count);
  }
  return text(1);
}

// The link from the names to the ranked list: "View all 14 flagged neighborhoods".
export function flaggedLink(forecast) {
  return forecast.flagged === 1 ? "View the flagged neighborhood" : `View all ${forecast.flagged} flagged neighborhoods`;
}

// "Issued Wednesday, November 25, 6:41 PM, Boston time": the evening before the forecast date.
export function issuedText(forecast) {
  const part = Object.fromEntries(ISSUED_DAY.formatToParts(new Date(forecast.issuedAt))
    .map(({type, value}) => [type, value]));
  return `Issued ${part.weekday}, ${part.month} ${part.day}, ${part.hour}:${part.minute} ${part.dayPeriod}, Boston time`;
}

export function modelText(forecast) {
  return `Model version ${forecast.modelVersion}`;
}

export function thresholdLabel(threshold) {
  return `Flagged at ${approx(threshold)}${cutText(threshold)} or more`;
}

// The card's chance: "9.58% chance", and with rule 2 its exact cut-off: "9.62% chance · Below the 9.64% flag
// threshold".
export function chanceLine(row) {
  return row.note ? `${row.text} chance · ${row.note}` : `${row.text} chance`;
}

// What the card says first, in reading order: "Hyde Park · Below flag threshold · 9.58% chance".
export function cardLead(row) {
  return `${row.unit} · ${row.status} · ${chanceLine(row)}`;
}

const FAILURE_TITLES = {
  "missing": "No forecast to show",
  "bad-date": "That date is not valid",
  "server": "The forecast could not be read",
  "network": "The forecast service is unreachable",
  "malformed": "This forecast cannot be shown",
};

// The heading of the card that replaces the map's colors; the message under it is failureMessage's.
export function failureTitle(kind) {
  return FAILURE_TITLES[kind] ?? FAILURE_TITLES.malformed;
}

// The model, run and data a forecast came from, short enough to read out: the model version, the MLflow run id
// and the manifest sha256.
export function traceLine(forecast) {
  const data = forecast.dataVersion.replace(/^sha256:/, "").slice(0, 12);
  return `${modelText(forecast)} · run ${forecast.modelRunId.slice(0, 8)} · data ${data}`;
}

export function failureMessage(kind, date, now = new Date(), detail = "") {
  if (kind === "bad-date") {
    return `${JSON.stringify(date)} is not a date. Pick one with the date control, or end the link with ?date=YYYY-MM-DD.`;
  }
  const day = dateLabel(date);
  const tomorrow = bostonTomorrow(now);
  if (kind === "missing") {
    if (date > tomorrow) return `There is no forecast for ${day} yet. Forecasts are made one evening ahead.`;
    if (date === tomorrow) {
      return `The forecast for ${day} is not published yet. The evening run makes it after ${EVENING_RUN}.`;
    }
    return `There is no forecast for ${day}. Forecasts exist only for days the evening run ran.`;
  }
  if (kind === "network") {
    return `The forecast service could not be reached, so the forecast for ${day} cannot be shown. Try again later.`;
  }
  if (kind === "server") {
    return `The forecast service could not read the forecast for ${day} (${detail}). Try again in a few minutes.`;
  }
  return `The forecast for ${day} cannot be shown: ${detail}.`;
}

function failed(kind, date, now, detail = "") {
  return {ok: false, kind, date, message: failureMessage(kind, date, now, detail)};
}

export function forecastPath(date) {
  return `forecasts/${date}`;
}

// One date's forecast: {ok: true, date, forecast} or {ok: false, kind, date, message}. kind is "bad-date"
// (422, or not a date at all, which is never sent), "missing" (404), "server" (any other error status),
// "network" (no answer) or "malformed" (200 with rows the page cannot trust). units are the boundary
// file's neighborhoods, which a test holds equal to the contract's 24.
export async function loadForecast(date, {units, fetchImpl = globalThis.fetch, now = new Date()}) {
  if (!isDate(date)) return failed("bad-date", date, now);
  let response;
  try {
    response = await fetchImpl(forecastPath(date), {headers: {Accept: "application/json"}});
  } catch {
    return failed("network", date, now);
  }
  if (response.status === 404) return failed("missing", date, now);
  if (response.status === 422) return failed("bad-date", date, now);
  if (!response.ok) return failed("server", date, now, `error ${response.status}`);
  let rows;
  try {
    rows = await response.json();
  } catch {
    return failed("malformed", date, now, "the answer is not JSON");
  }
  const problem = rowsProblem(rows, date, units);
  if (problem) return failed("malformed", date, now, problem);
  return {ok: true, date, forecast: summarize(rows)};
}

// The page's first load. A link with ?date= shows that date or says why it cannot. Without one the page shows
// tomorrow on the Boston calendar, and until the evening run has published it, today's forecast with a note,
// so the map is not empty all day.
export async function loadInitial(search, {units, fetchImpl = globalThis.fetch, now = new Date()}) {
  const asked = new URLSearchParams(search).get("date");
  if (asked !== null) return loadForecast(asked, {units, fetchImpl, now});
  const tomorrow = bostonTomorrow(now);
  const result = await loadForecast(tomorrow, {units, fetchImpl, now});
  if (result.ok || result.kind !== "missing") return result;
  const today = await loadForecast(bostonToday(now), {units, fetchImpl, now});
  if (!today.ok) return result;
  return {
    ...today,
    notice: `The forecast for ${dateLabel(tomorrow)} is not published yet: the evening run makes it after `
      + `${EVENING_RUN}. This is today's forecast.`,
  };
}
