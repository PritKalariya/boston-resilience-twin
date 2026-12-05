"""The files a brief is built from, each read and checked against its contract (#173).

For the forecast day D (as_of + 1):

- forecasts/<D>.parquet (docs/contracts/forecast-file.md, forecast/v1): the flagged neighborhoods, their
  probabilities and the threshold. Its data_version and model_version must be the request's: the evening run
  asks for the brief of the forecast it has just written, and a rerun that has rewritten the file since makes
  the request stale. A brief of another forecast than the one asked for is never written.
- manifests/<as_of>.json (docs/contracts/data-manifest.md, manifest/v1): the sha256 of its bytes is the
  forecast's data_version, which proves it is the manifest the forecast was built from. It names the
  forecast rows file.
- the forecast rows file at the manifest's files.forecast_rows.content_path: each neighborhood's model inputs
  for D, which the associations quote (docs/contracts/predict.md). content_path must be the object of the
  manifest's own md5, and the bytes read must have that md5 and size_bytes (docs/contracts/data-manifest.md),
  so the associations, and the critic that checks them, read the file the manifest describes.
- the newest monitoring/<date>.json dated on or before D (docs/contracts/monitoring-output.md, monitoring/v1),
  or none before the first is written. The listing's delimiter leaves out monitoring/decisions/.

A missing file raises MissingInput, a file that breaks its contract BadInput, a forecast that is not the
request's Stale. A storage failure passes through as bucket.StorageError.
"""

from __future__ import annotations

import hashlib
import io
import json
import math
import re
from dataclasses import dataclass
from datetime import date, timedelta

import pyarrow.parquet as pq

from agents.bucket import Bucket, NotFound

FORECAST_CONTRACT = b"forecast/v1"
MANIFEST_CONTRACT = "manifest/v1"
MONITORING_CONTRACT = "monitoring/v1"
FORECAST_COLUMNS = ("unit", "forecast_date", "as_of", "probability", "prediction", "threshold", "model_version",
                    "data_version")
MONITORING_NAME = re.compile(r"monitoring/([0-9]{4}-[0-9]{2}-[0-9]{2})\.json")
DVC_MD5 = re.compile(r"[0-9a-f]{32}")


class MissingInput(Exception):
    """A file the brief needs does not exist."""


class BadInput(Exception):
    """A file breaks its contract; the message says how."""


class Stale(Exception):
    """The forecast is not the one the request names: a rerun rewrote it."""


@dataclass(frozen=True)
class Forecast:
    uri: str
    forecast_date: date
    as_of: date
    threshold: float
    model_version: str
    data_version: str
    rows: tuple[dict, ...]  # unit, probability and prediction of every row, as the file has them

    def flagged(self) -> list[dict]:
        """The rows with prediction 1, most probable first and then by unit, as the contract orders them."""
        return sorted((row for row in self.rows if row["prediction"] == 1),
                      key=lambda row: (-row["probability"], row["unit"]))


@dataclass(frozen=True)
class Monitoring:
    uri: str
    document: dict


@dataclass(frozen=True)
class RowsFile:
    """The forecast rows file a manifest names: its URI, and the md5 and size its bytes must have."""
    uri: str
    md5: str
    size_bytes: int


@dataclass(frozen=True)
class Inputs:
    forecast: Forecast
    rows_uri: str
    rows: dict[str, dict]  # each flagged unit's row of the forecast rows file
    monitoring: Monitoring | None


def is_number(value) -> bool:
    """A finite int or float: a value a claim can carry. bool is not one, nor NaN."""
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _read(bucket: Bucket, path: str, what: str) -> bytes:
    try:
        return bucket.read(path)
    except NotFound:
        raise MissingInput(f"no {what}: {bucket.uri(path)} does not exist") from None


def _table(data: bytes, uri: str):
    try:
        return pq.read_table(io.BytesIO(data))
    except Exception as exc:  # pyarrow raises several types for bytes that are not parquet
        raise BadInput(f"{uri} is not readable parquet: {type(exc).__name__}") from None


def _single(rows: list[dict], column: str, uri: str):
    values = {row[column] for row in rows}
    if len(values) != 1:
        raise BadInput(f"{uri} has {len(values)} values of {column}, but every row shares one")
    return values.pop()


def read_forecast(bucket: Bucket, forecast_date: date) -> Forecast:
    path = f"forecasts/{forecast_date.isoformat()}.parquet"
    uri = bucket.uri(path)
    table = _table(_read(bucket, path, "forecast file"), uri)
    if (table.schema.metadata or {}).get(b"contract") != FORECAST_CONTRACT:
        raise BadInput(f"{uri} has no contract=forecast/v1 key-value metadata")
    missing = [column for column in FORECAST_COLUMNS if column not in table.column_names]
    if missing:
        raise BadInput(f"{uri} has no column {', '.join(missing)}")
    rows = table.select(list(FORECAST_COLUMNS)).to_pylist()
    if not rows:
        raise BadInput(f"{uri} has no rows")
    if _single(rows, "forecast_date", uri) != forecast_date:
        raise BadInput(f"{uri} holds a forecast for another day than {forecast_date}")
    as_of = _single(rows, "as_of", uri)
    if as_of != forecast_date - timedelta(days=1):
        raise BadInput(f"{uri} has as_of {as_of}, not the day before {forecast_date}")
    threshold = _single(rows, "threshold", uri)
    if not is_number(threshold) or not 0 <= threshold <= 1:
        raise BadInput(f"{uri} has the threshold {threshold!r}, not a number from 0 to 1")
    units = [row["unit"] for row in rows]
    if not all(isinstance(unit, str) and unit for unit in units) or len(set(units)) != len(units):
        raise BadInput(f"{uri} names a neighborhood twice or not at all")
    for row in rows:
        probability, prediction = row["probability"], row["prediction"]
        if not is_number(probability) or not 0 <= probability <= 1:
            raise BadInput(f"{uri} gives {row['unit']} the probability {probability!r}, not a number from 0 to 1")
        if prediction != int(probability >= threshold):
            raise BadInput(f"{uri} gives {row['unit']} the prediction {prediction!r}, but its probability {probability} "
                           f"against the threshold {threshold} makes it {int(probability >= threshold)}")
    return Forecast(uri=uri, forecast_date=forecast_date, as_of=as_of, threshold=threshold,
                    model_version=_single(rows, "model_version", uri), data_version=_single(rows, "data_version", uri),
                    rows=tuple({key: row[key] for key in ("unit", "probability", "prediction")} for row in rows))


def read_rows_file(bucket: Bucket, forecast: Forecast) -> RowsFile:
    """The forecast rows file, from the manifest the forecast was built from. Its content_path must be the object
    of its own md5, which the contract computes it from (data-manifest.md), not just any object of the DVC remote:
    a path and an md5 that disagree would have the associations quote another file."""
    path = f"manifests/{forecast.as_of.isoformat()}.json"
    data = _read(bucket, path, "data manifest")
    if "sha256:" + hashlib.sha256(data).hexdigest() != forecast.data_version:
        raise Stale(f"{bucket.uri(path)} is not the manifest {forecast.uri} was built from: its sha256 is not the "
                    f"forecast's data_version {forecast.data_version}, so a rerun is rewriting the evening's files")
    try:
        manifest = json.loads(data)
        contract, as_of = manifest["contract"], manifest["as_of"]
        entry = manifest["files"]["forecast_rows"]
        content_path, md5, size_bytes = entry["content_path"], entry["md5"], entry["size_bytes"]
    except (ValueError, KeyError, TypeError):
        raise BadInput(f"{bucket.uri(path)} is not a data manifest with files.forecast_rows content_path, md5 and "
                       "size_bytes") from None
    if contract != MANIFEST_CONTRACT or as_of != forecast.as_of.isoformat():
        raise BadInput(f"{bucket.uri(path)} is not the {MANIFEST_CONTRACT} manifest of {forecast.as_of}")
    if not isinstance(md5, str) or not DVC_MD5.fullmatch(md5):
        raise BadInput(f"{bucket.uri(path)} gives the forecast rows file the md5 {md5!r}, not 32 lowercase hex digits")
    if not isinstance(size_bytes, int) or isinstance(size_bytes, bool) or size_bytes <= 0:
        raise BadInput(f"{bucket.uri(path)} gives the forecast rows file the size_bytes {size_bytes!r}, not a "
                       "positive integer")
    expected = f"gs://{bucket.name}/dvc/files/md5/{md5[:2]}/{md5[2:]}"
    if content_path != expected:
        raise BadInput(f"{bucket.uri(path)} names the forecast rows file {content_path!r}, not {expected}, the "
                       "object of its md5 in the DVC remote")
    return RowsFile(uri=expected, md5=md5, size_bytes=size_bytes)


def read_rows(bucket: Bucket, rows_file: RowsFile, forecast_date: date, units: set[str]) -> dict[str, dict]:
    """Each unit's row for forecast_date in the forecast rows file, parsed only once its bytes have the
    manifest's md5 and size_bytes."""
    uri = rows_file.uri
    try:
        data = bucket.read_uri(uri)
    except NotFound:
        raise MissingInput(f"no forecast rows file: {uri} does not exist") from None
    md5 = hashlib.md5(data, usedforsecurity=False).hexdigest()
    if (len(data), md5) != (rows_file.size_bytes, rows_file.md5):
        raise BadInput(f"{uri} is {len(data)} bytes with md5 {md5}, not the {rows_file.size_bytes} bytes with md5 "
                       f"{rows_file.md5} its manifest gives")
    table = _table(data, uri)
    if not {"unit", "forecast_date"} <= set(table.column_names):
        raise BadInput(f"{uri} has no unit or forecast_date column")
    rows: dict[str, dict] = {}
    for row in table.to_pylist():
        if row["unit"] in units and row["forecast_date"] == forecast_date:
            if row["unit"] in rows:
                raise BadInput(f"{uri} has two rows for {row['unit']} on {forecast_date}")
            rows[row["unit"]] = row
    missing = sorted(units - set(rows))
    if missing:
        raise BadInput(f"{uri} has no row for {', '.join(missing)} on {forecast_date}")
    return rows


def newest_monitoring(bucket: Bucket, on_or_before: date) -> Monitoring | None:
    """The newest monitoring file dated on or before the day, or None when there is none yet."""
    dated = []
    for name in bucket.list("monitoring/"):
        match = MONITORING_NAME.fullmatch(name)
        if not match:
            continue
        try:
            day = date.fromisoformat(match.group(1))
        except ValueError:
            continue
        if day <= on_or_before:
            dated.append((day, name))
    if not dated:
        return None
    _, path = max(dated)
    data = _read(bucket, path, "monitoring file")
    try:
        document = json.loads(data)
    except ValueError:
        raise BadInput(f"{bucket.uri(path)} is not JSON") from None
    if not isinstance(document, dict) or document.get("contract") != MONITORING_CONTRACT:
        raise BadInput(f"{bucket.uri(path)} is not a {MONITORING_CONTRACT} file")
    return Monitoring(bucket.uri(path), document)


def load(bucket: Bucket, forecast_date: date, data_version: str, model_version: str) -> Inputs:
    forecast = read_forecast(bucket, forecast_date)
    if (forecast.data_version, forecast.model_version) != (data_version, model_version):
        raise Stale(f"{forecast.uri} is data_version {forecast.data_version} and model_version {forecast.model_version}, "
                    f"not the request's {data_version} and {model_version}: it was rewritten after the request")
    rows_file = read_rows_file(bucket, forecast)
    units = {row["unit"] for row in forecast.flagged()}
    rows = read_rows(bucket, rows_file, forecast_date, units) if units else {}
    return Inputs(forecast=forecast, rows_uri=rows_file.uri, rows=rows,
                  monitoring=newest_monitoring(bucket, forecast_date))
