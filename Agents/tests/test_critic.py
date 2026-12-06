"""The critic (#174): the D5 brief passes against the D5 files, each broken copy of it fails with its own failure and
no other, and the service runs this critic before it stores a brief (D19).

The D5 brief is checked against the contract's fixture files as they are: the forecast, the manifest of 2026-11-25
(whose sha256 is the brief's data_version) and the forecast rows file at that manifest's content_path. The critic
does not hash the forecast rows file, so the fixture manifest's md5, which the rows fixture's bytes do not have,
does not matter here; conftest.py's consistent evening rewrites it for the agent, which does hash it.
"""

import copy
import hashlib
import io
import json
from collections.abc import Callable
from dataclasses import dataclass

import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from conftest import (BUCKET, DATA_VERSION, DAY, FIXTURES, FORECAST, MANIFEST, MODEL_VERSION, ROWS_BYTES, SCHEMAS,
                      FakeBucket, FakeGemini, fixture_files, monitoring_file, passing_text)
from fastapi.testclient import TestClient
from scenarios import EVENINGS, with_threshold

from agents import app as service
from agents import critic
from agents.app import create_app, load_critic
from agents.bucket import StorageError
from agents.critic import CAUSE_WORDS, check
from agents.publish import Request, run
from agents.schema import Schema

SCHEMA = Schema(SCHEMAS / "agent-brief.schema.json")
D5_BRIEF = json.loads((FIXTURES / "forecasts" / "2026-11-26.brief.json").read_bytes())
D5_MANIFEST = (FIXTURES / MANIFEST).read_bytes()
D5_ROWS_URI = json.loads(D5_MANIFEST)["files"]["forecast_rows"]["content_path"]
D5_ROWS = D5_ROWS_URI.removeprefix(f"gs://{BUCKET}/")
D5_FILES = {FORECAST: (FIXTURES / FORECAST).read_bytes(), MANIFEST: D5_MANIFEST, D5_ROWS: ROWS_BYTES}
FORECAST_URI = f"gs://{BUCKET}/{FORECAST}"
MANIFEST_URI = f"gs://{BUCKET}/{MANIFEST}"
# A DVC object in the data bucket that is not the forecast rows file: the manifest's processed features file.
FEATURES_URI = json.loads(D5_MANIFEST)["files"]["features"]["content_path"]
# The monitoring file of the brief with model health measured: the 2026-12-03 fixture, dated before the forecast.
MEASURED = "monitoring/2026-11-25.json"
MEASURED_URI = f"gs://{BUCKET}/{MEASURED}"
# Another monitoring file dated before the forecast, for model health taken from two files.
OLDER = "monitoring/2026-11-24.json"
OLDER_URI = f"gs://{BUCKET}/{OLDER}"
NOT_V1 = json.dumps({**json.loads(monitoring_file("2026-12-03.json")), "contract": "monitoring/v2"}).encode()
DEEP_JSON = b"[" * 100_000 + b"]" * 100_000  # valid JSON, nested past the parser's recursion limit
NOT_MEASURED = "Model health is not measured yet because no forecast has been graded."
ROWS_CLAIMS = (3, 4, 6, 7, 9, 10)  # the D5 brief's claims on the forecast rows file
NOT_ALLOWED = "is not one of the contract's sources"
NOTHING = "nothing in the brief can be checked without its forecast file: "


def measured() -> tuple[dict, dict[str, bytes]]:
    """The D5 brief with model health measured: the 2026-12-03 monitoring fixture as the evening's file, its 30-day
    F-score and recall and its fairness gap in model_health, a claim on each (c11 to c13), and a text that gives
    them in place of the sentence that says health is not measured."""
    brief, document = copy.deepcopy(D5_BRIEF), json.loads(monitoring_file("2026-12-03.json"))
    for name, field in (("f1", "windows.30d.f1.value"), ("recall", "windows.30d.recall.value"),
                        ("fairness_gap", "fairness.gap.value")):
        value = document
        for part in field.split("."):
            value = value[part]
        brief["model_health"][name] = {"value": value, "reason": None}
        brief["claims"].append({"id": f"c{len(brief['claims']) + 1}", "value": value, "display": f"{value:.2f}",
                                "source": {"file": MEASURED_URI, "field": field, "row": None}})
    brief["text"] = brief["text"].replace(
        NOT_MEASURED, "Over the latest thirty days the F-score is 0.43, the recall 0.70 and the fairness gap 0.24.")
    return brief, {**D5_FILES, MEASURED: monitoring_file("2026-12-03.json")}


Change = Callable[[dict, dict], None]  # changes a brief, or the bucket's files, in place


def edit(change: Callable[[dict], object]) -> Change:
    return lambda brief, files: change(brief)


def claim(number: int, **fields) -> Change:
    """Set fields of claim c<number>; file, field and row are its source's."""
    def change(brief, files):
        target = brief["claims"][number - 1]
        for key, value in fields.items():
            (target["source"] if key in ("file", "field", "row") else target)[key] = value
    return change


def text(old: str, new: str) -> Change:
    def change(brief, files):
        assert old in brief["text"], old
        brief["text"] = brief["text"].replace(old, new)
    return change


def add(sentence: str) -> Change:
    return edit(lambda brief: brief.update(text=f"{brief['text']} {sentence}"))


def steps(*changes: Change) -> Change:
    def change(brief, files):
        for one in changes:
            one(brief, files)
    return change


def bucket_file(path: str, data: bytes | None) -> Change:
    """Replace a file in the bucket, or remove it (None)."""
    def change(brief, files):
        if data is None:
            del files[path]
        else:
            files[path] = data
    return change


def forecast_without(column: str) -> Change:
    def change(brief, files):
        sink = io.BytesIO()
        pq.write_table(pq.read_table(io.BytesIO(files[FORECAST])).drop_columns([column]), sink)
        files[FORECAST] = sink.getvalue()
    return change


def forecast_rows(change_rows: Callable[[list[dict]], object]) -> Change:
    """Change the forecast file's rows, keeping its schema and its key-value metadata."""
    def change(brief, files):
        table = pq.read_table(io.BytesIO(files[FORECAST]))
        rows = table.to_pylist()
        change_rows(rows)
        sink = io.BytesIO()
        pq.write_table(pa.Table.from_pylist(rows, schema=table.schema), sink)
        files[FORECAST] = sink.getvalue()
    return change


def forecast_metadata(metadata: dict | None) -> Change:
    """Replace the forecast file's key-value metadata."""
    def change(brief, files):
        sink = io.BytesIO()
        pq.write_table(pq.read_table(io.BytesIO(files[FORECAST])).replace_schema_metadata(metadata), sink)
        files[FORECAST] = sink.getvalue()
    return change


def manifest_bytes(data: bytes) -> Change:
    """Store data as the manifest, with the forecast's and the brief's data_version set to its sha256, so the critic
    takes it for the manifest the forecast was built from and reads on."""
    version = "sha256:" + hashlib.sha256(data).hexdigest()
    versions = forecast_rows(lambda rows: [row.update(data_version=version) for row in rows])

    def change(brief, files):
        files[MANIFEST] = data
        versions(brief, files)
        brief["data_version"] = version
    return change


def manifest(change_document: Callable[[dict], object]) -> Change:
    """The D5 manifest with its JSON changed, stored as manifest_bytes does."""
    document = json.loads(D5_MANIFEST)
    change_document(document)
    return manifest_bytes(json.dumps(document).encode())


def unfound(reason: str) -> tuple[str, ...]:
    """The failures when the forecast rows file cannot be found: one per claim on it, and the associations'."""
    why = f"the forecast rows file cannot be found: {MANIFEST_URI} {reason}"
    return (*(f"c{number}: {why}" for number in ROWS_CLAIMS), f"the associations cannot be checked: {why}")


@dataclass(frozen=True)
class Broken:
    name: str
    change: Change
    expect: tuple[str, ...]  # how each failure it must cause begins, and no other
    measured: bool = False  # start from the D5 brief with model health measured


BROKEN = (
    # 1. Every number matches its cited source exactly.
    Broken("a value that is not its source's", claim(1, value=0.0962), ("c1: value 0.0962 is not the source's 0.096 (",)),
    Broken("a display rounded wrong", steps(claim(2, display="0.18"), text("probability 0.19", "probability 0.18")),
           ("c2: display 0.18 is not the value 0.1873 shown with 2 decimals (0.19)",)),
    Broken("a display inside a word", text("is 14.8;", "is 14.8m;"),
           ("c4: 14.8 does not stand in the text as a whole number",)),
    Broken("a number with no claim", add("Issued at 23:41."), ("the text shows 23, 41, which no claim has",)),
    Broken("a minus sign that is not a hyphen", text("probability 0.19", "probability \u22120.19"),
           ("the text shows \u22120.19, which no claim has",)),
    Broken("a number in other numerals", add("About ½ of the requests are trees."),
           ("the text shows ½, which no claim has",)),
    Broken("two claims with one id", claim(10, id="c9"), ("c9: 2 claims have this id",)),
    Broken("another day's forecast file", claim(1, file=f"gs://{BUCKET}/forecasts/2026-11-25.parquet"),
           (f"c1: gs://{BUCKET}/forecasts/2026-11-25.parquet {NOT_ALLOWED}",)),
    Broken("a DVC object that is not the forecast rows file", claim(1, file=FEATURES_URI),
           (f"c1: {FEATURES_URI} {NOT_ALLOWED}",)),
    Broken("a path that is not a full URI", claim(1, file=FORECAST), (f"c1: {FORECAST} {NOT_ALLOWED}",)),
    Broken("a file in another bucket, never read", claim(1, file="gs://another-bucket/forecasts/2026-11-26.parquet"),
           (f"c1: gs://another-bucket/forecasts/2026-11-26.parquet {NOT_ALLOWED}",)),
    Broken("a monitoring file dated after the forecast", claim(1, file=f"gs://{BUCKET}/monitoring/2026-11-27.json"),
           (f"c1: gs://{BUCKET}/monitoring/2026-11-27.json {NOT_ALLOWED}",)),
    Broken("a forecast rows file that does not exist", bucket_file(D5_ROWS, None),
           tuple(f"c{number}: {D5_ROWS_URI} does not exist" for number in ROWS_CLAIMS)),
    Broken("a forecast rows file that is not parquet", bucket_file(D5_ROWS, b"not parquet"),
           tuple(f"c{number}: {D5_ROWS_URI} is not readable parquet" for number in ROWS_CLAIMS)),
    Broken("a monitoring file that is not JSON", bucket_file(MEASURED, b"not json"),
           tuple(f"c{number}: {MEASURED_URI} is not JSON" for number in (11, 12, 13)), measured=True),
    Broken("a monitoring file that is not monitoring/v1", bucket_file(MEASURED, NOT_V1),
           tuple(f"c{number}: {MEASURED_URI} is not a monitoring/v1 file" for number in (11, 12, 13)), measured=True),
    Broken("a monitoring file nested too deeply", bucket_file(MEASURED, DEEP_JSON),
           tuple(f"c{number}: {MEASURED_URI} is nested too deeply to read" for number in (11, 12, 13)), measured=True),
    Broken("a manifest that is not the forecast's", bucket_file(MANIFEST, D5_MANIFEST + b"\n"),
           unfound("is not the manifest the forecast was built from")),
    Broken("no manifest", bucket_file(MANIFEST, None), unfound("does not exist")),
    Broken("a manifest with no forecast rows path",
           manifest(lambda document: document["files"]["forecast_rows"].pop("content_path")),
           unfound("has no files.forecast_rows.content_path")),
    Broken("a forecast rows path outside the DVC remote",
           manifest(lambda document: document["files"]["forecast_rows"].update(
               content_path="gs://another-bucket/rows.parquet")),
           unfound("gives its path as 'gs://another-bucket/rows.parquet', not an object of the DVC remote")),
    Broken("a manifest nested too deeply", manifest_bytes(DEEP_JSON), unfound("is nested too deeply to read")),
    Broken("a row that is not in the file", claim(1, row={"unit": "Nowhere", "date": "2026-11-26"}),
           (f"c1: {FORECAST_URI} has no row for Nowhere on 2026-11-26",)),
    Broken("a row of another day", claim(1, row={"unit": "Dorchester", "date": "2026-11-25"}),
           ("c1: the row's date 2026-11-25 is not the brief's forecast_date 2026-11-26",)),
    Broken("a column that is not in the file", claim(1, field="threshold_mph"),
           (f"c1: {FORECAST_URI} has no column threshold_mph",)),
    Broken("a column that is not a number", claim(1, field="model_version"),
           (f"c1: model_version of Dorchester on 2026-11-26 in {FORECAST_URI} is '1', not a number",)),
    Broken("a claim on a parquet file with no row", claim(1, row=None), (f"c1: a claim on {FORECAST_URI} names its row",)),
    Broken("a claim on a monitoring file with a row", claim(11, row={"unit": "Dorchester", "date": "2026-11-26"}),
           ("c11: a claim on a monitoring file has no row",), measured=True),
    Broken("a monitoring field that is not in the file", claim(11, field="windows.30d.f2.value"),
           (f"c11: {MEASURED_URI} has no field windows.30d.f2.value", "model_health.f1 is 0.4308, but no claim gives it"),
           measured=True),
    Broken("an association with no claim",
           edit(lambda brief: brief["flagged"][0]["associations"].append({"feature": "tree_rel28", "value": 1.0})),
           ("Dorchester's association tree_rel28 has no claim on the forecast rows file",)),
    Broken("a model_health value with no claim", edit(lambda brief: brief["model_health"]["f1"].update(value=0.5)),
           ("model_health.f1 is 0.5, but no claim gives it",), measured=True),
    Broken("model health from two monitoring files",
           steps(bucket_file(OLDER, monitoring_file("2026-12-03.json")), claim(13, file=OLDER_URI)),
           (f"model_health's values come from {OLDER_URI} and {MEASURED_URI}",), measured=True),
    Broken("f1 and recall from two windows",
           steps(claim(12, field="windows.7d.recall.value", value=0.7143, display="0.71"),
                 edit(lambda brief: brief["model_health"]["recall"].update(value=0.7143)),
                 text("the recall 0.70", "the recall 0.71")),
           ("model_health's f1 and recall come from the 30d and 7d windows",), measured=True),
    # 2. The flagged neighborhoods match the forecast file.
    Broken("a flagged neighborhood left out of flagged", edit(lambda brief: brief["flagged"].pop()),
           ("flagged is Dorchester 0.1873, Roxbury 0.1421, but",)),
    Broken("flagged in another order", edit(lambda brief: brief["flagged"].reverse()),
           ("flagged is Mattapan 0.096, Roxbury 0.1421, Dorchester 0.1873, but",)),
    Broken("a probability that is not the forecast's", edit(lambda brief: brief["flagged"][1].update(probability=0.15)),
           ("flagged is Dorchester 0.1873, Roxbury 0.15, Mattapan 0.096, but",)),
    Broken("an unflagged neighborhood in flagged", edit(lambda brief: brief["flagged"].append(
        {"unit": "Hyde Park", "probability": 0.0958, "associations": []})),
           ("flagged is Dorchester 0.1873, Roxbury 0.1421, Mattapan 0.096, Hyde Park 0.0958, but",)),
    Broken("another data_version", edit(lambda brief: brief.update(data_version="sha256:" + "0" * 64)),
           (f"data_version sha256:{'0' * 64} is not the forecast file's {D5_BRIEF['data_version']}",)),
    Broken("another model_version", edit(lambda brief: brief.update(model_version="2")),
           ("model_version 2 is not the forecast file's 1",)),
    Broken("a flagged neighborhood the text leaves out", text("Mattapan", "the third neighborhood"),
           ("the text does not name Mattapan, flagged in the forecast file",)),
    Broken("an unflagged neighborhood in the text", add("Allston is quiet."),
           ("the text names Allston, which the forecast file does not flag",)),
    Broken("West Roxbury for Roxbury", text("Roxbury", "West Roxbury"),
           ("the text does not name Roxbury,", "the text names West Roxbury,")),
    Broken("an unflagged neighborhood in capitals", add("ALLSTON is quiet."),
           ("the text names Allston, which the forecast file does not flag",)),
    Broken("West Roxbury with a no-break space", text("Roxbury", "West\u00a0Roxbury"),
           ("the text does not name Roxbury,", "the text names West Roxbury,")),
    # 3. No input is described as a cause.
    Broken("a cause word about a neighborhood", add("Dorchester is flagged because of the strong gust."),
           ("a sentence that names Dorchester uses 'because', which states a cause",)),
    Broken("a cause word about an input's number", add("A gust of 14.8 drives the requests."),
           ("a sentence that names the number of c4 uses 'drives', which states a cause",)),
    Broken("a cause word about an input's column", add("A high tree_rel7 leads to more requests."),
           ("a sentence that names tree_rel7 uses 'leads to', which states a cause",)),
    Broken("another form of a cause verb", add("Gusts like these may lead to more requests in Roxbury."),
           ("a sentence that names Roxbury uses 'lead to', which states a cause",)),
    Broken("a cause in plain words", add("Strong gust forecasts caused these flags."),
           ("the sentence \"Strong gust forecasts caused these flags.\" uses 'caused', which states a cause",)),
    Broken("inputs in plain words that drive the surge", add("Strong gusts and tree requests drive the surge."),
           ("the sentence \"Strong gusts and tree requests drive the surge.\" uses 'drive', which states a cause",)),
    Broken("a cause word about model health that names a neighborhood",
           add("Model health is not measured in Dorchester because its storms are rare."),
           ("a sentence that names Dorchester uses 'because', which states a cause",)),
    Broken("driving", add("Strong gusts are driving the flags in Dorchester, Roxbury and Mattapan."),
           ("a sentence that names Dorchester, Roxbury, Mattapan uses 'driving', which states a cause",)),
    Broken("explain", add("Gusts explain the flag in Roxbury."),
           ("a sentence that names Roxbury uses 'explain', which states a cause",)),
    Broken("a cause word split from its neighborhood by e.g.",
           add("Gusts like these may trigger more requests, e.g. in Dorchester."),
           ("a sentence that names Dorchester uses 'trigger', which states a cause",)),
    Broken("a cause word split from its neighborhood by a line break",
           add("Gusts like these may trigger more requests\nin Dorchester."),
           ("a sentence that names Dorchester uses 'trigger', which states a cause",)),
    Broken('associations without "not causes"', text("not causes", "not proof"),
           ('the brief has associations, so the text must say the inputs are associations, "not causes"',)),
    # Without its forecast file nothing else is checked.
    Broken("no forecast file", bucket_file(FORECAST, None), (f"{NOTHING}{FORECAST_URI} does not exist",)),
    Broken("a forecast file that is not parquet", bucket_file(FORECAST, b"not parquet"),
           (f"{NOTHING}{FORECAST_URI} is not readable parquet",)),
    Broken("a forecast file with no prediction column", forecast_without("prediction"),
           (f"{NOTHING}{FORECAST_URI} has no column prediction",)),
    Broken("a forecast file that is not forecast/v1", forecast_metadata(None),
           (f"{NOTHING}{FORECAST_URI} has no contract=forecast/v1 key-value metadata",)),
    Broken("a forecast row whose prediction is not 0 or 1", forecast_rows(lambda rows: rows[0].update(prediction=2)),
           (f"{NOTHING}{FORECAST_URI} has no rows, or a row without a unit",)),
)


def changed(change: Callable[[dict], object]) -> dict:
    brief = copy.deepcopy(D5_BRIEF)
    change(brief)
    return brief


OUT_OF_SHAPE = {
    "not an object": ["a", "list"],
    "another contract": changed(lambda brief: brief.update(contract="brief/v2")),
    "no claims": changed(lambda brief: brief.pop("claims")),
    "a forecast_date that is not a date": changed(lambda brief: brief.update(forecast_date="26 November")),
    "a forecast_date that is no day": changed(lambda brief: brief.update(forecast_date="2026-02-30")),
    "a flagged row with no associations": changed(lambda brief: brief["flagged"][0].pop("associations")),
    "model_health without fairness_gap": changed(lambda brief: brief["model_health"].pop("fairness_gap")),
    "a claim whose value is text": changed(lambda brief: brief["claims"][0].update(value="0.096")),
    "a claim whose value is true": changed(lambda brief: brief["claims"][9].update(value=True)),
    "a claim whose source has no row": changed(lambda brief: brief["claims"][0]["source"].pop("row")),
    "a claim whose value is too large for a float": changed(lambda brief: brief["claims"][0].update(value=10**400)),
}


def test_the_d5_brief_passes():
    # The contract's example says "because" in a sentence that names no input or neighborhood, which passes.
    assert NOT_MEASURED in D5_BRIEF["text"]
    assert check(D5_BRIEF, FakeBucket(D5_FILES).read_uri) == []


def test_a_brief_with_model_health_measured_passes():
    brief, files = measured()
    assert SCHEMA.errors(brief) == []
    assert check(brief, FakeBucket(files).read_uri) == []


def test_a_cause_word_in_a_sentence_about_model_health_passes():
    # A sentence with a monitoring claim's number and no input or neighborhood may give a reason, as the D5 brief's
    # "Model health is not measured yet because no forecast has been graded." does.
    brief, files = measured()
    brief["text"] += " The recall is 0.70 because most surges were caught."
    assert check(brief, FakeBucket(files).read_uri) == []


@pytest.mark.parametrize("case", BROKEN, ids=[case.name for case in BROKEN])
def test_each_broken_copy_fails_with_its_own_failure_and_no_other(case):
    brief, files = measured() if case.measured else (copy.deepcopy(D5_BRIEF), dict(D5_FILES))
    case.change(brief, files)
    found = check(brief, FakeBucket(files).read_uri)
    assert len(found) == len(case.expect), found
    for expected in case.expect:
        assert any(failure.startswith(expected) for failure in found), (expected, found)


@pytest.mark.parametrize("name", OUT_OF_SHAPE)
def test_a_brief_out_of_shape_is_one_failure_not_a_crash(name):
    [failure] = check(OUT_OF_SHAPE[name], FakeBucket(D5_FILES).read_uri)
    assert failure.startswith("the brief is not in brief/v1's shape: ")


def test_each_file_is_read_once():
    bucket, reads = FakeBucket(D5_FILES), []

    def read(uri):
        reads.append(uri)
        return bucket.read_uri(uri)

    assert check(D5_BRIEF, read) == []
    assert sorted(reads) == sorted([FORECAST_URI, MANIFEST_URI, D5_ROWS_URI])


def test_a_storage_failure_passes_up():
    bucket = FakeBucket(D5_FILES)
    bucket.broken.add(D5_ROWS)
    with pytest.raises(StorageError, match="failed with status 503"):
        check(D5_BRIEF, bucket.read_uri)


@pytest.mark.parametrize("words,numbers", [
    ("tree_rel7 and tree_rel28 are columns", []),
    ("issued 2026-11-26", ["2026", "11", "26"]),
    ("a probability of 0.10.", ["0.10"]),
    ("a low of -3.5, or .5, over 7d", ["-3.5", ".5", "7"]),
    ("a dip of \u22123.5", ["\u22123.5"]),
])
def test_what_counts_as_a_number_in_the_text(words, numbers):
    assert critic.NUMBER.findall(words) == numbers


@pytest.mark.parametrize("words,sentences", [
    ("Dorchester is flagged. Gusts are strong.", ["Dorchester is flagged.", "Gusts are strong."]),
    ("A probability of 0.19. Next one! Then?", ["A probability of 0.19.", "Next one!", "Then?"]),
    ("Gusts may trigger more requests, e.g. Dorchester sees more.", None),
    ("Gusts rise, i.e. Roxbury.", None),
    ("Gusts may trigger more requests\nin Dorchester.", None),
    ("It is 0.19. in Dorchester.", None),
])
def test_where_a_sentence_ends(words, sentences):
    # None: one sentence. A split too many would put a cause word and its neighborhood in different sentences.
    assert critic.SENTENCE_END.split(words) == (sentences or [words])


def test_a_name_is_read_in_any_case_and_spacing_and_longest_first():
    units = ("Allston", "Roxbury", "West Roxbury", " ")
    text = "ALLSTON, west roxbury and West\u00a0Roxbury; then Roxbury's and West\n Roxbury."
    assert critic._names(text, units) == ["Allston", "West Roxbury", "West Roxbury", "Roxbury", "West Roxbury"]
    assert critic._names(text, ()) == []


def test_the_critic_knows_every_cause_word_and_the_bucket_of_brief_csv(settings):
    assert set(settings.cause_words) == set(CAUSE_WORDS)
    assert critic.BUCKET == settings.data_bucket


def test_the_service_finds_this_critic_and_publishes_through_it(settings, monkeypatch):
    bucket, gemini = FakeBucket(fixture_files()), FakeGemini(passing_text)
    monkeypatch.setattr(service.storage, "Bucket", lambda name, session: bucket)
    monkeypatch.setattr(service, "Gemini", lambda session, settings: gemini)
    assert load_critic() is check
    client = TestClient(create_app(settings, session_factory=object, sleep=lambda seconds: None))
    assert client.get("/health").json()["critic"] is True
    body = client.post("/brief", json={"forecast_date": DAY.isoformat(), "data_version": DATA_VERSION,
                                       "model_version": MODEL_VERSION, "max_model_calls": 1}).json()
    assert (body["status"], body["failures"]) == ("published", [])
    assert check(json.loads(bucket.writes[0][1]), bucket.read_uri) == []


@pytest.mark.parametrize("evening", EVENINGS, ids=[evening.name for evening in EVENINGS])
def test_every_evening_of_the_eval_set_is_published_through_the_critic(evening, settings):
    bucket = FakeBucket(evening.files())
    outcome = run(Request(DAY, DATA_VERSION, MODEL_VERSION, 1), bucket=bucket, gemini=FakeGemini(passing_text),
                  critic=check, settings=settings, schema=SCHEMA, sleep=lambda seconds: None)
    assert (outcome.status, outcome.model_calls) == ("published", 1), outcome.failures
    assert check(json.loads(bucket.writes[0][1]), bucket.read_uri) == []


def test_a_forecast_replaced_while_gemini_writes_is_not_published(settings):
    bucket = FakeBucket(fixture_files())
    replaced = with_threshold(bucket.files[FORECAST], 0.15)  # flags Dorchester only

    def replace_then_write(prompt):
        bucket.files[FORECAST] = replaced  # a rerun rewrites the forecast after the brief was built
        return passing_text(prompt)

    outcome = run(Request(DAY, DATA_VERSION, MODEL_VERSION, 1), bucket=bucket, gemini=FakeGemini(replace_then_write),
                  critic=check, settings=settings, schema=SCHEMA, sleep=lambda seconds: None)
    assert (outcome.status, bucket.writes) == ("rejected", [])
    assert outcome.attempts[0]["result"] == "critic_failed"
    assert any(failure.startswith("critic: c1: value 0.096 is not the source's 0.15") for failure in outcome.failures)
    assert any(failure.startswith("critic: flagged is ") for failure in outcome.failures)
