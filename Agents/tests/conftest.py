"""Shared test setup (#173): no network, the repository paths, the D5 fixtures in a fake bucket, a fake Gemini.

Tests use fixture files and fakes only, never the network; CI also runs the container with `--network none`.
The guard is Serving/tests/conftest.py's (and .github/component-template's): Unix sockets and loopback stay
allowed. The tests run in the image (WORKDIR /app, tests at /app/tests) and in a checkout (Agents/tests), so
every path is found from either layout.

FakeBucket holds one consistent evening built from the contract's fixtures, at the paths the bucket has them:
the forecast for 2026-11-26, the manifest of 2026-11-25 (whose sha256 is the forecast's data_version) and the
forecast rows file at the manifest's content_path. The fixture manifest gives the rows file an md5 and a size
that the fixture's bytes do not have, and the agent refuses such a file, so the evening stores the rows file
under its own md5, rewrites the manifest's forecast_rows entry to name it, and sets the forecast's data_version
to the new manifest's sha256. A test adds monitoring files as it needs them.

contract_failures() checks a brief by the contract's rules, written here from docs/contracts/agent-brief.md
and docs/contracts/tests/test_contracts.py, apart from the agent's code: the tests show that what the agent
publishes passes v1, whatever the D20 critic adds.
"""

from __future__ import annotations

import hashlib
import io
import json
import re
import socket
from dataclasses import replace
from datetime import date
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from agents.bucket import Bucket, NotFound, StorageError
from agents.config import Settings, load
from agents.gemini import GeminiError, Reply

HERE = Path(__file__).resolve().parent


def find(*candidates: Path) -> Path:
    for candidate in candidates:
        if candidate.exists():
            return candidate
    raise FileNotFoundError(f"none of {[str(c) for c in candidates]} exists")


# In the image HERE.parent is /app; in a checkout HERE.parent is Agents/ and HERE.parents[1] the repository root.
CONTRACTS = find(HERE.parent / "contracts", HERE.parents[1] / "docs" / "contracts")
SCHEMAS = CONTRACTS / "schemas"
FIXTURES = CONTRACTS / "fixtures"
CONFIG = find(HERE.parent / "config")
LOCK = find(HERE.parent / "Model-Development" / "requirements.lock",
            HERE.parents[1] / "Model-Development" / "requirements.lock")
REQUIREMENTS = find(HERE.parent / "Agents" / "requirements.txt", HERE.parent / "requirements.txt")

BUCKET = "boston-resilience-twin-data"
PROJECT = "brt-project-two"
DAY = date(2026, 11, 26)
MODEL_VERSION = "1"
FORECAST = "forecasts/2026-11-26.parquet"
MANIFEST = "manifests/2026-11-25.json"


def md5_of(data: bytes) -> str:
    return hashlib.md5(data, usedforsecurity=False).hexdigest()


def dvc_path(md5: str) -> str:
    """The path of an md5's object in the DVC remote (docs/contracts/data-manifest.md)."""
    return f"dvc/files/md5/{md5[:2]}/{md5[2:]}"


def manifest_naming(rows: bytes) -> bytes:
    """The fixture manifest with files.forecast_rows naming these bytes: their object, md5 and size. Compact JSON
    with sorted keys, as the fixture is written."""
    document = json.loads((FIXTURES / "manifests" / "2026-11-25.json").read_bytes())
    md5 = md5_of(rows)
    document["files"]["forecast_rows"] = {"content_path": f"gs://{BUCKET}/{dvc_path(md5)}", "md5": md5,
                                          "size_bytes": len(rows)}
    return json.dumps(document, sort_keys=True, separators=(",", ":")).encode()


def with_data_version(forecast: bytes, data_version: str) -> bytes:
    """The forecast file with every row's data_version replaced, its key-value metadata kept."""
    table = pq.read_table(io.BytesIO(forecast))
    index = table.schema.get_field_index("data_version")
    field = table.schema.field(index)
    changed = table.set_column(index, field, pa.array([data_version] * table.num_rows, type=field.type))
    sink = io.BytesIO()
    pq.write_table(changed.replace_schema_metadata(table.schema.metadata), sink)
    return sink.getvalue()


# The consistent evening (the module docstring says why the manifest and the forecast are rewritten).
ROWS_BYTES = (FIXTURES / "forecast-rows" / "2026-11-25" / "features.parquet").read_bytes()
ROWS_MD5 = md5_of(ROWS_BYTES)
ROWS = dvc_path(ROWS_MD5)
ROWS_URI = f"gs://{BUCKET}/{ROWS}"
MANIFEST_BYTES = manifest_naming(ROWS_BYTES)
DATA_VERSION = "sha256:" + hashlib.sha256(MANIFEST_BYTES).hexdigest()
FORECAST_BYTES = with_data_version((FIXTURES / "forecasts" / "2026-11-26.parquet").read_bytes(), DATA_VERSION)


class NetworkBlocked(RuntimeError):
    pass


LOOPBACK = {"127.0.0.1", "::1"}


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    real_connect = socket.socket.connect
    real_lookup = socket.getaddrinfo

    def guarded_connect(sock, address):
        if sock.family == getattr(socket, "AF_UNIX", None):
            return real_connect(sock, address)
        if isinstance(address, tuple) and address[0] in LOOPBACK:
            return real_connect(sock, address)
        raise NetworkBlocked(f"test tried to connect to {address!r}; use a fixture file or a fake instead")

    def blocked_lookup(host, *args, **kwargs):
        if host in LOOPBACK:
            return real_lookup(host, *args, **kwargs)
        raise NetworkBlocked(f"test tried to look up {host!r}; use a fixture file or a fake instead")

    monkeypatch.setattr(socket.socket, "connect", guarded_connect)
    monkeypatch.setattr(socket, "getaddrinfo", blocked_lookup)


class FakeBucket:
    """The Bucket methods over a dict of path to bytes. writes records every write; a path in broken makes its
    read fail as the store would."""

    def __init__(self, files: dict[str, bytes], name: str = BUCKET):
        self.name = name
        self.files = dict(files)
        self.writes: list[tuple[str, bytes, str, dict]] = []
        self.broken: set[str] = set()

    def uri(self, path: str) -> str:
        return f"gs://{self.name}/{path}"

    def path_of(self, uri: str) -> str:
        return Bucket.path_of(self, uri)

    def read(self, path: str) -> bytes:
        if path in self.broken:
            raise StorageError(f"reading {self.uri(path)} failed with status 503")
        if path not in self.files:
            raise NotFound(f"{self.uri(path)} does not exist")
        return self.files[path]

    def read_uri(self, uri: str) -> bytes:
        return self.read(self.path_of(uri))

    def list(self, prefix: str) -> list[str]:
        return sorted(path for path in self.files if path.startswith(prefix) and "/" not in path[len(prefix):])

    def write(self, path: str, data: bytes, content_type: str, metadata: dict) -> None:
        self.writes.append((path, data, content_type, metadata))
        self.files[path] = data


def fixture_files() -> dict[str, bytes]:
    """The consistent evening's three files, at the paths the bucket has them."""
    return {FORECAST: FORECAST_BYTES, MANIFEST: MANIFEST_BYTES, ROWS: ROWS_BYTES}


def monitoring_file(name: str) -> bytes:
    return (FIXTURES / "monitoring" / name).read_bytes()


@pytest.fixture
def bucket() -> FakeBucket:
    return FakeBucket(fixture_files())


@pytest.fixture(scope="session")
def base_settings() -> Settings:
    return load(CONFIG, PROJECT, SCHEMAS)


@pytest.fixture
def settings(base_settings) -> Settings:
    return base_settings


def with_settings(settings: Settings, **changes) -> Settings:
    return replace(settings, **changes)


KEY_LINE = re.compile(r"^\{(f[0-9]+)\}: (.*)$", re.MULTILINE)
FLAGGED_LINE = re.compile(r"^Flagged neighborhoods, most probable first: (.*)\.$", re.MULTILINE)


def passing_text(prompt: str) -> str:
    """A text that follows every rule, written from a prompt alone, as Gemini is asked to."""
    sentences = ["Advisory forecast for tomorrow, for human review."]
    flagged = FLAGGED_LINE.search(prompt)
    if flagged:
        sentences.append(f"Flagged neighborhoods: {flagged.group(1)}.")
    sentences += [f"{label}: {{{key}}}." for key, label in KEY_LINE.findall(prompt)]
    sentences.append("The inputs named go with the flags; they are associations, not causes.")
    return " ".join(sentences)


class FakeGemini:
    """Plays its script in order: a string is the reply's text, a callable writes it from the prompt, an
    exception is raised. prompts records every (system, prompt) it was given."""

    model = "gemini-fake"

    def __init__(self, *script):
        self.script = list(script)
        self.prompts: list[tuple[str, str]] = []

    def generate(self, system: str, prompt: str) -> Reply:
        self.prompts.append((system, prompt))
        if not self.script:
            raise AssertionError("FakeGemini was called more often than its script allows")
        step = self.script.pop(0)
        if isinstance(step, GeminiError):
            raise step
        text = step(prompt) if callable(step) else step
        return Reply(text=text, usage={"promptTokenCount": 900, "totalTokenCount": 1200})


def number_token(display: str) -> re.Pattern:
    """The contract's rule 3, as docs/contracts/tests/test_contracts.py writes it."""
    return re.compile(r"(?<![\w.])" + re.escape(display) + r"(?!\w|\.\d)")


def _source_value(source: dict, files: dict[str, bytes]):
    path = source["file"].removeprefix(f"gs://{BUCKET}/")
    if source["row"] is None:
        found = json.loads(files[path])
        for part in source["field"].split("."):
            found = found[part]
        return found
    rows = pq.read_table(io.BytesIO(files[path])).to_pylist()
    matches = [row for row in rows if row["unit"] == source["row"]["unit"]
               and row["forecast_date"].isoformat() == source["row"]["date"]]
    assert len(matches) == 1, source
    return matches[0][source["field"]]


def contract_failures(brief: dict, files: dict[str, bytes]) -> list[str]:
    """What breaks the contract's critic rules and its rules for flagged and associations; empty when nothing."""
    failures = []
    ids = [claim["id"] for claim in brief["claims"]]
    if len(set(ids)) != len(ids):
        failures.append("claim ids repeat")
    for claim in brief["claims"]:
        decimals = len(claim["display"].split(".")[1]) if "." in claim["display"] else 0
        if claim["display"] != f"{claim['value']:.{decimals}f}":
            failures.append(f"{claim['id']}: display {claim['display']} is not its value at {decimals} decimals")
        if not number_token(claim["display"]).search(brief["text"]):
            failures.append(f"{claim['id']}: {claim['display']} is not a whole number in the text")
        if _source_value(claim["source"], files) != claim["value"]:
            failures.append(f"{claim['id']}: the value is not its source's")
    forecast = pq.read_table(io.BytesIO(files[FORECAST])).to_pylist()
    expected = sorted(((row["unit"], row["probability"]) for row in forecast if row["prediction"] == 1),
                      key=lambda pair: (-pair[1], pair[0]))
    if [(row["unit"], row["probability"]) for row in brief["flagged"]] != expected:
        failures.append("flagged is not the forecast's prediction-1 rows in the contract's order")
    for row in brief["flagged"]:
        for association in row["associations"]:
            if not any(claim["value"] == association["value"] and claim["source"]["field"] == association["feature"]
                       and claim["source"]["row"] == {"unit": row["unit"], "date": brief["forecast_date"]}
                       and claim["source"]["file"] == ROWS_URI for claim in brief["claims"]):
                failures.append(f"{row['unit']} {association['feature']} has no claim on the forecast rows file")
    return failures
