"""The input files: read from the bucket, checked against their contracts, and refused when they break one."""

import hashlib
import io
import json
from datetime import date

import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from conftest import (BUCKET, DATA_VERSION, DAY, FIXTURES, FORECAST, MANIFEST, MODEL_VERSION, ROWS, ROWS_URI,
                      monitoring_file)

from agents import inputs
from agents.bucket import StorageError
from agents.inputs import BadInput, MissingInput, Stale


def forecast_table() -> pa.Table:
    return pq.read_table(FIXTURES / "forecasts" / "2026-11-26.parquet")


def rows_table() -> pa.Table:
    return pq.read_table(FIXTURES / "forecast-rows" / "2026-11-25" / "features.parquet")


def parquet_bytes(table: pa.Table) -> bytes:
    sink = io.BytesIO()
    pq.write_table(table, sink)
    return sink.getvalue()


def with_column(table: pa.Table, name: str, values: list) -> pa.Table:
    index = table.schema.get_field_index(name)
    field = table.schema.field(index)
    changed = table.set_column(index, field, pa.array(values, type=field.type))
    return changed.replace_schema_metadata(table.schema.metadata)


def column(table: pa.Table, name: str) -> list:
    return table.column(name).to_pylist()


def load(bucket, data_version=DATA_VERSION, model_version=MODEL_VERSION):
    return inputs.load(bucket, DAY, data_version, model_version)


def test_the_fixtures_load(bucket):
    found = load(bucket)
    assert found.forecast.uri == f"gs://{BUCKET}/{FORECAST}"
    assert (found.forecast.forecast_date, found.forecast.as_of) == (DAY, date(2026, 11, 25))
    assert found.forecast.threshold == 0.096
    assert (found.forecast.model_version, found.forecast.data_version) == (MODEL_VERSION, DATA_VERSION)
    assert [row["unit"] for row in found.forecast.flagged()] == ["Dorchester", "Roxbury", "Mattapan"]
    assert found.rows_uri == ROWS_URI
    assert sorted(found.rows) == ["Dorchester", "Mattapan", "Roxbury"]
    assert found.rows["Dorchester"]["tree_rel7"] == 2.37
    assert found.monitoring is None


def test_flagged_ties_are_ordered_by_unit():
    forecast = inputs.Forecast(uri="u", forecast_date=DAY, as_of=date(2026, 11, 25), threshold=0.1, model_version="1",
                               data_version=DATA_VERSION, rows=(
                                   {"unit": "Roxbury", "probability": 0.2, "prediction": 1},
                                   {"unit": "Allston", "probability": 0.2, "prediction": 1},
                                   {"unit": "Fenway", "probability": 0.3, "prediction": 1},
                                   {"unit": "Back Bay", "probability": 0.05, "prediction": 0}))
    assert [row["unit"] for row in forecast.flagged()] == ["Fenway", "Allston", "Roxbury"]


@pytest.mark.parametrize("data_version,model_version", [("sha256:" + "0" * 64, MODEL_VERSION), (DATA_VERSION, "2")])
def test_a_request_for_another_forecast_is_stale(bucket, data_version, model_version):
    with pytest.raises(Stale, match="was rewritten after the request"):
        load(bucket, data_version, model_version)


def test_a_manifest_that_is_not_the_forecasts_is_stale(bucket):
    bucket.files[MANIFEST] = bucket.files[MANIFEST] + b" "
    with pytest.raises(Stale, match="is not the manifest .* was built from"):
        load(bucket)


@pytest.mark.parametrize("path,what", [(FORECAST, "no forecast file"), (MANIFEST, "no data manifest"),
                                       (ROWS, "no forecast rows file")])
def test_a_missing_file_is_named(bucket, path, what):
    del bucket.files[path]
    with pytest.raises(MissingInput, match=f"{what}: gs://{BUCKET}/{path} does not exist"):
        load(bucket)


def broken_forecasts():
    table = forecast_table()
    n = table.num_rows
    probabilities = column(table, "probability")
    yield "no contract metadata", table.replace_schema_metadata({}), "no contract=forecast/v1"
    yield "a missing column", table.drop_columns(["threshold"]).replace_schema_metadata(table.schema.metadata), \
        "has no column threshold"
    yield "no rows", table.slice(0, 0), "has no rows"
    yield "another day", with_column(table, "forecast_date", [date(2026, 11, 27)] * n), "another day than 2026-11-26"
    yield "a wrong as_of", with_column(table, "as_of", [date(2026, 11, 24)] * n), "not the day before"
    yield "two thresholds", with_column(table, "threshold", [0.096] * (n - 1) + [0.2]), "2 values of threshold"
    yield "a threshold above 1", with_column(table, "threshold", [1.5] * n), "not a number from 0 to 1"
    yield "a NaN probability", with_column(table, "probability", [float("nan")] + probabilities[1:]), \
        "the probability nan"
    yield "a wrong prediction", with_column(table, "prediction", [1 - p for p in column(table, "prediction")]), \
        "makes it"
    units = column(table, "unit")
    yield "a repeated unit", with_column(table, "unit", [units[1]] + units[1:]), "twice or not at all"


@pytest.mark.parametrize("name,table,message", list(broken_forecasts()), ids=[c[0] for c in broken_forecasts()])
def test_a_forecast_that_breaks_its_contract_is_refused(bucket, name, table, message):
    bucket.files[FORECAST] = parquet_bytes(table)
    with pytest.raises(BadInput, match=message):
        load(bucket)


def test_bytes_that_are_not_parquet_are_refused(bucket):
    bucket.files[FORECAST] = b"not parquet"
    with pytest.raises(BadInput, match="is not readable parquet"):
        load(bucket)


def with_manifest(bucket, data: bytes) -> str:
    """A new manifest and the forecast rewritten to name it, as one consistent evening would have them."""
    version = "sha256:" + hashlib.sha256(data).hexdigest()
    bucket.files[MANIFEST] = data
    table = forecast_table()
    bucket.files[FORECAST] = parquet_bytes(with_column(table, "data_version", [version] * table.num_rows))
    return version


def manifest(**changes) -> bytes:
    document = json.loads((FIXTURES / "manifests" / "2026-11-25.json").read_bytes())
    document.update(changes)
    return json.dumps(document).encode()


@pytest.mark.parametrize("data,message", [
    (b"{", "is not a data manifest"),
    (manifest(files={}), "is not a data manifest"),
    (manifest(contract="manifest/v2"), "is not the manifest/v1 manifest of 2026-11-25"),
    (manifest(as_of="2026-11-24"), "is not the manifest/v1 manifest of 2026-11-25"),
    (manifest(files={"forecast_rows": {"content_path": "gs://another-bucket/dvc/files/md5/9c/2e5a1d7b3f48e6a0d4c8b2f1e97a35"}}),
     "not an object of the DVC remote"),
    (manifest(files={"forecast_rows": {"content_path": f"gs://{BUCKET}/forecast/2026-11-25/features.parquet"}}),
     "not an object of the DVC remote"),
])
def test_a_manifest_that_breaks_its_contract_is_refused(bucket, data, message):
    version = with_manifest(bucket, data)
    with pytest.raises(BadInput, match=message):
        load(bucket, data_version=version)


def test_rows_that_break_their_contract_are_refused(bucket):
    table = rows_table()
    bucket.files[ROWS] = b"not parquet"
    with pytest.raises(BadInput, match="is not readable parquet"):
        load(bucket)
    bucket.files[ROWS] = parquet_bytes(table.drop_columns(["forecast_date"]))
    with pytest.raises(BadInput, match="no unit or forecast_date column"):
        load(bucket)
    keep = [unit != "Dorchester" for unit in column(table, "unit")]
    bucket.files[ROWS] = parquet_bytes(table.filter(pa.array(keep)))
    with pytest.raises(BadInput, match="has no row for Dorchester on 2026-11-26"):
        load(bucket)
    twice = [unit == "Roxbury" for unit in column(table, "unit")]
    bucket.files[ROWS] = parquet_bytes(pa.concat_tables([table, table.filter(pa.array(twice))]))
    with pytest.raises(BadInput, match="two rows for Roxbury"):
        load(bucket)


def test_with_nothing_flagged_the_rows_are_not_read(bucket):
    table = forecast_table()
    table = with_column(table, "threshold", [0.99] * table.num_rows)
    bucket.files[FORECAST] = parquet_bytes(with_column(table, "prediction", [0] * table.num_rows))
    del bucket.files[ROWS]
    found = load(bucket)
    assert found.forecast.flagged() == [] and found.rows == {}


def test_no_monitoring_file_gives_none(bucket):
    bucket.files["monitoring/decisions/2026-11-27.json"] = monitoring_file("2026-11-27.json")
    bucket.files["monitoring/notes.txt"] = b"not a monitoring file"
    bucket.files["monitoring/2026-13-45.json"] = b"{}"
    assert load(bucket).monitoring is None


def test_the_newest_monitoring_file_on_or_before_the_forecast_day_is_read(bucket):
    bucket.files["monitoring/2026-11-20.json"] = monitoring_file("2026-11-27.json")
    bucket.files["monitoring/2026-11-25.json"] = monitoring_file("2026-12-03.json")
    bucket.files["monitoring/2026-11-27.json"] = b"after the forecast day: never read"
    found = load(bucket).monitoring
    assert found.uri == f"gs://{BUCKET}/monitoring/2026-11-25.json"
    assert found.document["windows"]["30d"]["f1"] == {"value": 0.4308, "reason": None}


@pytest.mark.parametrize("data,message", [(b"{", "is not JSON"), (b'{"contract": "monitoring/v2"}', "monitoring/v1"),
                                          (b"[]", "monitoring/v1")])
def test_a_monitoring_file_that_breaks_its_contract_is_refused(bucket, data, message):
    bucket.files["monitoring/2026-11-25.json"] = data
    with pytest.raises(BadInput, match=message):
        load(bucket)


def test_a_storage_failure_passes_through(bucket):
    bucket.broken.add(MANIFEST)
    with pytest.raises(StorageError, match="status 503"):
        load(bucket)
