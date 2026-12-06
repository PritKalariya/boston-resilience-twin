"""The critic (D20, #174): the deterministic check every brief passes before it is stored (ADR-044).

check(brief, read) is the function the service finds at startup (app.load_critic, ADR-044 decision 6). read(uri)
returns the bytes of a file in the data bucket (bucket.Bucket.read_uri). check returns what is wrong with the brief,
one failure per item; an empty list is a pass. No model is involved, so the same brief and files always give the
same answer.

The critic reads every file it compares against and imports none of the code that builds or reviews the brief
(inputs.py, brief.py, checks.py): its rules are written again from docs/contracts/agent-brief.md, so a mistake in
making a brief is not repeated in checking it. It checks:

1. Every number matches its cited source exactly.
   - Each claim cites one of the contract's three files: the forecast file of the brief's forecast_date; a
     monitoring file dated on or before it; or the forecast rows file, the content_path of the manifest of the day
     before, whose sha256 must be the forecast's data_version. A claim on the forecast file or the forecast rows
     file names its row {unit, date: forecast_date}; a claim on a monitoring file names none.
   - The contract's rule for every claim: value is the source's value exactly (1), display is value at the
     display's decimals (2), and display stands in the text as a whole number (3). Claim ids are unique.
   - Every number in the text is a claim's display (the contract's v1 leaves this to #174). Every association has
     a claim on the forecast rows file for its unit, input and value, and every model_health value has a claim on
     that metric's field of a monitoring file.
2. The flagged neighborhoods match the forecast file. flagged is its rows with prediction 1, most probable first
   and then by unit, with their probabilities; data_version and model_version are its own; the text names every
   flagged neighborhood and no other, each match taking the longest name that fits ("West Roxbury" does not name
   Roxbury).
3. No input is described as a cause. No sentence that names an input (its column, or the display of a claim on
   the forecast rows file) or a neighborhood uses one of CAUSE_WORDS outside the phrase "not causes", and a brief
   with associations says "not causes". A cause word in a sentence that names neither passes, as in the
   contract's example: "Model health is not measured yet because no forecast has been graded."

A failure about a claim begins with its id (c3), so the service can name the key Gemini wrote ({f3}) when it asks
for a revision (publish.py). A file that does not exist is a failure, and without the forecast file nothing else is
checked. Any other storage failure passes up as bucket.StorageError, and the service answers 502. A source the
contract does not allow is never read. The forecast rows file is not hashed here: the agent checks its md5 and size
against the manifest when it builds the brief (inputs.read_rows), and the DVC remote names each object by its md5.
"""

from __future__ import annotations

import hashlib
import io
import json
import math
import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import date, timedelta

import pyarrow.parquet as pq

from agents.bucket import NotFound

CONTRACT = "brief/v1"
# The data bucket every source is in (the contract and its schema); test_critic.py checks it is brief.csv's.
BUCKET = "boston-resilience-twin-data"
PREFIX = f"gs://{BUCKET}/"
DAY = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
MONITORING = re.compile(re.escape(PREFIX) + r"monitoring/([0-9]{4}-[0-9]{2}-[0-9]{2})\.json")
DVC_OBJECT = re.compile(re.escape(PREFIX) + r"dvc/files/md5/[0-9a-f]{2}/[0-9a-f]{30}")
FORECAST_COLUMNS = ("unit", "forecast_date", "probability", "prediction", "model_version", "data_version")
# Each model_health metric and the monitoring fields it is copied from (docs/contracts/monitoring-output.md).
HEALTH_FIELDS = {
    "f1": ("windows.7d.f1.value", "windows.30d.f1.value"),
    "recall": ("windows.7d.recall.value", "windows.30d.recall.value"),
    "fairness_gap": ("fairness.gap.value",),
}
# Words that state a cause: brief.csv's cause_words, then the other forms of the same verbs. The critic keeps its
# own list instead of reading the agent's settings; test_critic.py fails when brief.csv has a word this lacks.
CAUSE_WORDS = (
    "because", "cause", "caused", "causes", "causing", "due to", "driven by", "drives", "drove", "leads to",
    "led to", "results in", "resulted in", "as a result", "owing to", "triggered by", "thanks to",
    "drive", "lead to", "leading to", "result in", "resulting in", "trigger", "triggers", "triggered", "triggering",
)
CAUSE = re.compile(r"\b(?:" + "|".join(sorted((r"\s+".join(re.escape(part) for part in word.split())
                                                for word in CAUSE_WORDS), key=len, reverse=True)) + r")\b",
                   re.IGNORECASE)
NOT_CAUSES = re.compile(r"\bnot\s+causes\b", re.IGNORECASE)
# A number in the text: digits that are not part of a word or of a longer number, with the sign and the points
# that touch them. "tree_rel7" holds none, "2026-11-26" three, and "0.19." one, 0.19.
NUMBER = re.compile(r"(?<![\w.])-?\.?[0-9]+(?:\.[0-9]+)*")
# A sentence ends at ".", "!" or "?" before white space, or at a line break; the point in 0.19 ends none.
SENTENCE_END = re.compile(r"(?<=[.!?])\s+|\n")


class _Unusable(Exception):
    """A source cannot give the value a claim names; the message says why."""


@dataclass(frozen=True)
class _Table:
    """A parquet file's column names and rows."""

    columns: tuple[str, ...]
    rows: list[dict]

    def rows_for(self, unit: str, day: str) -> list[dict]:
        return [row for row in self.rows if row.get("unit") == unit and str(row.get("forecast_date")) == day]


def number_token(display: str) -> re.Pattern:
    """display as a whole number: not inside a longer number or a word (the contract's rule 3)."""
    return re.compile(r"(?<![\w.])" + re.escape(display) + r"(?!\w|\.\d)")


def _names(text: str, units: Iterable[str]) -> list[str]:
    """The neighborhoods the text names, in order. Each match takes the longest name that fits, so "West
    Roxbury" names West Roxbury only."""
    longest_first = sorted(set(units), key=len, reverse=True)
    pattern = re.compile(r"(?<!\w)(?:" + "|".join(re.escape(unit) for unit in longest_first) + r")(?!\w)")
    return [match.group(0) for match in pattern.finditer(text)]


def _is_number(value) -> bool:
    """A finite int or float. bool is not one, as in JSON."""
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _day(text: str) -> date | None:
    """The date a YYYY-MM-DD text names, or None."""
    if not DAY.fullmatch(text):
        return None
    try:
        return date.fromisoformat(text)
    except ValueError:
        return None


def _parquet(uri: str, data: bytes) -> _Table:
    try:
        table = pq.read_table(io.BytesIO(data))
    except Exception as exc:  # pyarrow raises several types for bytes that are not parquet
        raise _Unusable(f"{uri} is not readable parquet ({type(exc).__name__})") from None
    return _Table(tuple(table.column_names), table.to_pylist())


def _monitoring(uri: str, data: bytes) -> dict:
    try:
        document = json.loads(data)
    except ValueError:
        raise _Unusable(f"{uri} is not JSON") from None
    if not isinstance(document, dict) or document.get("contract") != "monitoring/v1":
        raise _Unusable(f"{uri} is not a monitoring/v1 file")
    return document


class _Sources:
    """The files a brief is checked against, each read at most once. A file that cannot be used is kept as the
    reason, so every claim that cites it gives the same one."""

    def __init__(self, read: Callable[[str], bytes], forecast_date: str):
        self.read = read
        self.forecast_date = forecast_date
        self.day = date.fromisoformat(forecast_date)
        self.forecast_uri = f"{PREFIX}forecasts/{forecast_date}.parquet"
        self._files: dict[str, object] = {}  # each file read: what it parsed to, or why it cannot be used
        self._rows_uri: object = None  # the forecast rows file's URI once looked up, or why it cannot be found

    def _load(self, uri: str, parse: Callable[[str, bytes], object]):
        if uri not in self._files:
            try:
                self._files[uri] = parse(uri, self.read(uri))
            except NotFound:
                self._files[uri] = _Unusable(f"{uri} does not exist")
            except _Unusable as exc:
                self._files[uri] = exc
        found = self._files[uri]
        if isinstance(found, _Unusable):
            raise _Unusable(str(found))
        return found

    def forecast(self) -> _Table:
        """The forecast file, with the columns and the values the critic compares."""
        table = self._load(self.forecast_uri, _parquet)
        missing = [column for column in FORECAST_COLUMNS if column not in table.columns]
        if missing:
            raise _Unusable(f"{self.forecast_uri} has no column {', '.join(missing)}")
        if not table.rows or not all(isinstance(row["unit"], str) and _is_number(row["probability"])
                                     and row["prediction"] in (0, 1) for row in table.rows):
            raise _Unusable(f"{self.forecast_uri} has no rows, or a row without a unit, a probability or a "
                            "prediction of 0 or 1")
        return table

    def rows_uri(self) -> str:
        """The forecast rows file: the content_path of the manifest of the day before, whose sha256 is the
        forecast's data_version (docs/contracts/agent-brief.md, "Allowed source files")."""
        if self._rows_uri is None:
            try:
                self._rows_uri = self._find_rows_uri()
            except _Unusable as exc:
                self._rows_uri = exc
        if isinstance(self._rows_uri, _Unusable):
            raise _Unusable(str(self._rows_uri))
        return self._rows_uri

    def _find_rows_uri(self) -> str:
        uri = f"{PREFIX}manifests/{(self.day - timedelta(days=1)).isoformat()}.json"
        try:
            data = self.read(uri)
        except NotFound:
            raise _Unusable(f"the forecast rows file cannot be found: {uri} does not exist") from None
        if {str(row["data_version"]) for row in self.forecast().rows} != {"sha256:" + hashlib.sha256(data).hexdigest()}:
            raise _Unusable(f"the forecast rows file cannot be found: {uri} is not the manifest the forecast was "
                            "built from, as its sha256 is not the forecast's data_version")
        try:
            content_path = json.loads(data)["files"]["forecast_rows"]["content_path"]
        except (ValueError, KeyError, TypeError):
            raise _Unusable(f"the forecast rows file cannot be found: {uri} has no "
                            "files.forecast_rows.content_path") from None
        if not isinstance(content_path, str) or not DVC_OBJECT.fullmatch(content_path):
            raise _Unusable(f"the forecast rows file cannot be found: {uri} gives its path as {content_path!r}, "
                            f"not an object of the DVC remote in gs://{BUCKET}")
        return content_path

    def value_of(self, source: dict) -> tuple[object, str]:
        """The value a claim's source names, and where it was read. Raises _Unusable when there is none."""
        uri, field, row = source["file"], source["field"], source["row"]
        monitoring = MONITORING.fullmatch(uri)
        dated = _day(monitoring.group(1)) if monitoring else None
        if dated is not None and dated <= self.day:
            if row is not None:
                raise _Unusable(f"a claim on a monitoring file has no row, but this one names {row['unit']} on "
                                f"{row['date']}")
            found = self._load(uri, _monitoring)
            for part in field.split("."):
                if not isinstance(found, dict) or part not in found:
                    raise _Unusable(f"{uri} has no field {field}")
                found = found[part]
            return found, f"{field} in {uri}"
        if uri != self.forecast_uri and not (DVC_OBJECT.fullmatch(uri) and uri == self.rows_uri()):
            raise _Unusable(f"{uri} is not one of the contract's sources: the forecast file of {self.forecast_date}, "
                            "a monitoring file dated on or before it, or the forecast rows file its manifest names")
        if row is None:
            raise _Unusable(f"a claim on {uri} names its row {{unit, date}}, but this one has none")
        if row["date"] != self.forecast_date:
            raise _Unusable(f"the row's date {row['date']} is not the brief's forecast_date {self.forecast_date}")
        table = self._load(uri, _parquet)
        if field not in table.columns:
            raise _Unusable(f"{uri} has no column {field}")
        found = table.rows_for(row["unit"], row["date"])
        if len(found) != 1:
            raise _Unusable(f"{uri} has {f'{len(found)} rows' if found else 'no row'} for {row['unit']} on "
                            f"{row['date']}")
        return found[0][field], f"{field} of {row['unit']} on {row['date']} in {uri}"


def _shape(brief) -> str | None:
    """How the brief misses brief/v1's shape in the parts the critic reads, or None. The service validates the
    whole schema first (publish.py); this keeps a malformed brief a failure here, not a crash."""
    if not isinstance(brief, dict):
        return "it is not an object"
    if brief.get("contract") != CONTRACT:
        return f"contract is {brief.get('contract')!r}, not {CONTRACT}"
    for key, kind, words in (("forecast_date", str, "a string"), ("model_version", str, "a string"),
                             ("data_version", str, "a string"), ("text", str, "a string"),
                             ("flagged", list, "a list"), ("model_health", dict, "an object"),
                             ("claims", list, "a list")):
        if not isinstance(brief.get(key), kind):
            return f"{key} is missing or not {words}"
    if _day(brief["forecast_date"]) is None:
        return f"forecast_date {brief['forecast_date']!r} is not a date"
    for index, row in enumerate(brief["flagged"]):
        if not (isinstance(row, dict) and isinstance(row.get("unit"), str) and _is_number(row.get("probability"))
                and isinstance(row.get("associations"), list)
                and all(isinstance(association, dict) and isinstance(association.get("feature"), str)
                        and _is_number(association.get("value")) for association in row["associations"])):
            return f"flagged[{index}] is not a unit, a probability and associations, each a feature and a number"
    health = brief["model_health"]
    if set(health) != set(HEALTH_FIELDS) or not all(
            isinstance(metric, dict) and (metric.get("value") is None or _is_number(metric["value"]))
            for metric in health.values()):
        return "model_health is not f1, recall and fairness_gap, each with a value that is a number or null"
    for index, claim in enumerate(brief["claims"]):
        source = claim.get("source") if isinstance(claim, dict) else None
        row = source.get("row") if isinstance(source, dict) else None
        if not (isinstance(source, dict) and isinstance(claim.get("id"), str) and _is_number(claim.get("value"))
                and isinstance(claim.get("display"), str) and isinstance(source.get("file"), str)
                and isinstance(source.get("field"), str)
                and (row is None or (isinstance(row, dict) and isinstance(row.get("unit"), str)
                                     and isinstance(row.get("date"), str)))):
            return f"claims[{index}] is not an id, a number, a display and a source with a file, a field and a row"
    return None


def _claim_failures(brief: dict, sources: _Sources) -> list[str]:
    """Unique ids, and the contract's rule for every claim."""
    failures = []
    ids = [claim["id"] for claim in brief["claims"]]
    for claim_id in dict.fromkeys(claim_id for claim_id in ids if ids.count(claim_id) > 1):
        failures.append(f"{claim_id}: {ids.count(claim_id)} claims have this id; each claim needs its own")
    for claim in brief["claims"]:
        claim_id, value, display = claim["id"], claim["value"], claim["display"]
        try:
            found, where = sources.value_of(claim["source"])
        except _Unusable as exc:
            failures.append(f"{claim_id}: {exc}")
        else:
            if not _is_number(found):
                failures.append(f"{claim_id}: {where} is {found!r}, not a number")
            elif found != value:
                failures.append(f"{claim_id}: value {value!r} is not the source's {found!r} ({where})")
        decimals = len(display.split(".")[1]) if "." in display else 0
        shown = f"{value:.{decimals}f}"
        if display != shown:
            failures.append(f"{claim_id}: display {display} is not the value {value!r} shown with {decimals} "
                            f"decimal{'' if decimals == 1 else 's'} ({shown})")
        if not number_token(display).search(brief["text"]):
            failures.append(f"{claim_id}: {display} does not stand in the text as a whole number")
    return failures


def _association_failures(brief: dict, sources: _Sources) -> list[str]:
    """Every association has a claim on the forecast rows file for its unit, input and value."""
    named = [(row["unit"], association) for row in brief["flagged"] for association in row["associations"]]
    if not named:
        return []
    try:
        rows_uri = sources.rows_uri()
    except _Unusable as exc:
        return [f"the associations cannot be checked: {exc}"]
    failures = []
    for unit, association in named:
        source = {"file": rows_uri, "field": association["feature"],
                  "row": {"unit": unit, "date": brief["forecast_date"]}}
        if not any(claim["source"] == source and claim["value"] == association["value"] for claim in brief["claims"]):
            failures.append(f"{unit}'s association {association['feature']} has no claim on the forecast rows file "
                            "with its value")
    return failures


def _health_failures(brief: dict) -> list[str]:
    """Every model_health value has a claim on that metric's field of a monitoring file."""
    failures = []
    for name, fields in HEALTH_FIELDS.items():
        value = brief["model_health"][name].get("value")
        if value is not None and not any(MONITORING.fullmatch(claim["source"]["file"])
                                         and claim["source"]["field"] in fields and claim["value"] == value
                                         for claim in brief["claims"]):
            failures.append(f"model_health.{name} is {value!r}, but no claim gives it from a monitoring file's "
                            f"{' or '.join(fields)}")
    return failures


def _listed(pairs: list[tuple[str, float]]) -> str:
    return ", ".join(f"{unit} {probability!r}" for unit, probability in pairs) or "empty"


def _forecast_failures(brief: dict, forecast: _Table) -> list[str]:
    """flagged, data_version and model_version are the forecast file's."""
    failures = []
    expected = sorted(((row["unit"], row["probability"]) for row in forecast.rows if row["prediction"] == 1),
                      key=lambda pair: (-pair[1], pair[0]))
    found = [(row["unit"], row["probability"]) for row in brief["flagged"]]
    if found != expected:
        failures.append(f"flagged is {_listed(found)}, but the forecast file's rows with prediction 1, most probable "
                        f"first, are {_listed(expected)}")
    for key in ("data_version", "model_version"):
        values = sorted({str(row[key]) for row in forecast.rows})
        if values != [brief[key]]:
            failures.append(f"{key} {brief[key]} is not the forecast file's {' or '.join(values)}")
    return failures


def _text_failures(brief: dict, forecast: _Table) -> list[str]:
    """Every number in the text is a claim's, the text names the flagged neighborhoods and no other, and no
    sentence that names an input or a neighborhood states a cause."""
    text, claims = brief["text"], brief["claims"]
    failures = []
    displays = {claim["display"] for claim in claims}
    unclaimed = list(dict.fromkeys(number for number in NUMBER.findall(text) if number not in displays))
    if unclaimed:
        failures.append(f"the text shows {', '.join(unclaimed)}, which no claim has; every number in the text "
                        "needs a claim")
    units = [row["unit"] for row in forecast.rows]
    flagged = {row["unit"] for row in forecast.rows if row["prediction"] == 1}
    named = _names(text, units)
    unnamed = sorted(flagged - set(named))
    if unnamed:
        failures.append(f"the text does not name {', '.join(unnamed)}, flagged in the forecast file")
    others = list(dict.fromkeys(unit for unit in named if unit not in flagged))
    if others:
        failures.append(f"the text names {', '.join(others)}, which the forecast file does not flag")
    input_claims = [claim for claim in claims if DVC_OBJECT.fullmatch(claim["source"]["file"])]
    columns = sorted({association["feature"] for row in brief["flagged"] for association in row["associations"]}
                     | {claim["source"]["field"] for claim in input_claims})
    for sentence in SENTENCE_END.split(text):
        words = sorted({match.group(0).lower() for match in CAUSE.finditer(NOT_CAUSES.sub(" ", sentence))})
        if not words:
            continue
        inputs = [*dict.fromkeys(_names(sentence, units)),
                  *(column for column in columns if re.search(r"(?<!\w)" + re.escape(column) + r"(?!\w)", sentence)),
                  *(f"the number of {claim['id']}" for claim in input_claims
                    if number_token(claim["display"]).search(sentence))]
        if inputs:
            failures.append(f"a sentence that names {', '.join(inputs)} uses {', '.join(map(repr, words))}, which "
                            "states a cause; say the input is associated with the flag instead")
    if any(row["associations"] for row in brief["flagged"]) and not NOT_CAUSES.search(text):
        failures.append('the brief has associations, so the text must say the inputs are associations, "not causes"')
    return failures


def check(brief: dict, read: Callable[[str], bytes]) -> list[str]:
    """What is wrong with the brief, one failure per item; an empty list is a pass."""
    problem = _shape(brief)
    if problem:
        return [f"the brief is not in {CONTRACT}'s shape: {problem}"]
    sources = _Sources(read, brief["forecast_date"])
    try:
        forecast = sources.forecast()
    except _Unusable as exc:
        return [f"nothing in the brief can be checked without its forecast file: {exc}"]
    return [*_claim_failures(brief, sources), *_association_failures(brief, sources), *_health_failures(brief),
            *_forecast_failures(brief, forecast), *_text_failures(brief, forecast)]
