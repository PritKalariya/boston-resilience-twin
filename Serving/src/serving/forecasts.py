"""Read what brt-web serves from FORECASTS_ROOT: a day's forecast file (docs/contracts/forecast-file.md) as
JSON rows, and a day's brief (agent-brief.md) and the history file (history-file.md) as they are stored.

FORECASTS_ROOT is a local folder or gs://<bucket>/<prefix>. A bucket is read through the Cloud Storage
JSON API (alt=media) with google-auth's AuthorizedSession, as Model-Development/scripts/vertex_client.py
reads Google's APIs, so there is no storage client library. Readers check the file's key-value metadata
before its columns, and a JSON file's contract before passing it on: its producer checked it against its
schema before writing it, so it is not checked again on every request.
"""

from __future__ import annotations

import io
import json
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

import pyarrow.parquet as pq
import requests
from google.auth.exceptions import GoogleAuthError

CONTRACT_KEY = b"contract"
CONTRACT_VALUE = b"forecast/v1"
BRIEF_CONTRACT = "brief/v1"
HISTORY_CONTRACT = "history/v1"
SCOPES = ("https://www.googleapis.com/auth/devstorage.read_only",)
TIMEOUT_SECONDS = 30
TIMESTAMP_FORMAT = "%Y-%m-%dT%H:%M:%SZ"


class ForecastNotFound(Exception):
    """No such file; the message says which."""


class ForecastUnreadable(Exception):
    """A file or object that cannot be served; the message is the reason."""


class ForecastStorageError(Exception):
    """The store refused or failed; the message names the call and its status."""


def default_session():
    """An authorized requests session from Application Default Credentials."""
    import google.auth
    from google.auth.transport.requests import AuthorizedSession

    credentials, _ = google.auth.default(scopes=list(SCOPES))
    return AuthorizedSession(credentials)


def _split_gs(root: str) -> tuple[str, str]:
    bucket, _, prefix = root.removeprefix("gs://").partition("/")
    if not bucket:
        raise ForecastStorageError(f"FORECASTS_ROOT {root!r} names no bucket")
    return bucket, prefix.strip("/")


def read(root: str, name: str, missing: str, session=None) -> bytes:
    """The bytes of <root>/<name>; ForecastNotFound(missing) when there is no such file."""
    if root.startswith("gs://"):
        bucket, prefix = _split_gs(root)
        name = f"{prefix}/{name}" if prefix else name
        url = f"https://storage.googleapis.com/storage/v1/b/{quote(bucket, safe='')}/o/{quote(name, safe='')}?alt=media"
        try:
            response = session.get(url, timeout=TIMEOUT_SECONDS)
        except (requests.RequestException, GoogleAuthError) as exc:  # the store cannot be reached or refuses a token
            raise ForecastStorageError(f"cannot read gs://{bucket}/{name}: {type(exc).__name__}: {exc}") from None
        if response.status_code == 404:
            raise ForecastNotFound(missing)
        if response.status_code != 200:
            raise ForecastStorageError(f"reading gs://{bucket}/{name} failed with status {response.status_code}")
        return response.content
    path = Path(root) / name
    try:
        return path.read_bytes()
    except FileNotFoundError:
        raise ForecastNotFound(missing) from None
    except OSError as exc:
        raise ForecastStorageError(f"cannot read {path}: {exc}") from None


def fetch(root: str, date: str, session=None) -> bytes:
    """The bytes of <root>/<date>.parquet. date has already been checked as YYYY-MM-DD."""
    return read(root, f"{date}.parquet", f"no forecast for {date}", session)


def brief(root: str, date: str, session=None) -> bytes:
    """The stored bytes of <root>/<date>.brief.json, the brief of that forecast date (#173). date has already
    been checked as YYYY-MM-DD."""
    return document(read(root, f"{date}.brief.json", f"no brief for {date}", session), BRIEF_CONTRACT)


def history(root: str, session=None) -> bytes:
    """The stored bytes of <root>/history.json, which the evening run replaces each evening."""
    missing = "no history file yet: the evening run writes it"
    return document(read(root, "history.json", missing, session), HISTORY_CONTRACT)


def _not_json(name: str):
    raise ValueError(f"{name} is not a JSON value")


def document(data: bytes, contract: str) -> bytes:
    """data, unchanged, when it is a JSON object whose contract is the one named; ForecastUnreadable otherwise."""
    try:
        doc = json.loads(data, parse_constant=_not_json)
    except ValueError:  # UnicodeDecodeError and JSONDecodeError are ValueErrors too
        raise ForecastUnreadable(f"the file is not readable JSON, so not a {contract} file") from None
    if not isinstance(doc, dict) or doc.get("contract") != contract:
        raise ForecastUnreadable(f"the file is not a {contract} file: its contract is not {contract}")
    return data


def records(data: bytes) -> list[dict]:
    """The rows of a forecast file as the JSON of records.json: dates as YYYY-MM-DD, issued_at_utc as
    YYYY-MM-DDTHH:MM:SSZ. A file without contract=forecast/v1 metadata is refused."""
    try:
        table = pq.read_table(io.BytesIO(data))
    except Exception as exc:
        raise ForecastUnreadable(f"the forecast file is not readable parquet: {type(exc).__name__}") from None
    metadata = table.schema.metadata or {}
    if metadata.get(CONTRACT_KEY) != CONTRACT_VALUE:
        raise ForecastUnreadable("the forecast file has no contract=forecast/v1 key-value metadata")
    rows = table.to_pylist()
    for row in rows:
        for key, value in row.items():
            if isinstance(value, datetime):
                row[key] = value.astimezone(timezone.utc).strftime(TIMESTAMP_FORMAT)
            elif hasattr(value, "isoformat"):
                row[key] = value.isoformat()
    return rows
