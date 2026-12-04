"""monitoring.data and the bucket paths of monitoring.contracts (#169): the checks every read makes."""

from __future__ import annotations

import json
from datetime import date, timedelta

import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from builders import FORECAST_SCHEMA, Bucket, live_bucket
from conftest import FIXTURES

from monitoring import data
from monitoring.contracts import ContractError, local_path, repo_file

DAY = date(2026, 11, 26)


@pytest.fixture
def forecast(tmp_path):
    return Bucket(tmp_path).forecast(DAY, b"{}")


def rewrite(path, change, schema=FORECAST_SCHEMA):
    rows = pq.read_table(path).to_pylist()
    change(rows)
    pq.write_table(pa.Table.from_pylist(rows, schema=schema), path)


def test_the_contract_fixture_reads():
    frame = data.read_forecast(FIXTURES / "forecasts" / "2026-11-26.parquet")
    assert len(frame) == 24 and frame["forecast_date"].iloc[0] == DAY


def test_a_good_forecast_file(forecast):
    frame = data.read_forecast(forecast)
    assert list(frame.columns) == data.FORECAST_COLUMNS


@pytest.mark.parametrize(("change", "message"), [
    (lambda rows: rows.pop(), "23 rows"),
    (lambda rows: rows[0].update(model_version="4"), "disagree on model_version"),
    (lambda rows: rows[0].update(prediction=1 - rows[0]["prediction"]), "probability >= threshold"),
])
def test_a_forecast_file_that_breaks_a_rule(forecast, change, message):
    rewrite(forecast, change)
    with pytest.raises(ContractError, match=message):
        data.read_forecast(forecast)


def test_a_forecast_file_without_its_metadata_or_columns(forecast):
    rewrite(forecast, lambda rows: None, schema=FORECAST_SCHEMA.remove_metadata())
    with pytest.raises(ContractError, match="no contract=forecast/v1 metadata"):
        data.read_forecast(forecast)
    schema = FORECAST_SCHEMA.remove(FORECAST_SCHEMA.get_field_index("issued_at_utc"))
    rewrite(forecast, lambda rows: [r.pop("issued_at_utc") for r in rows], schema=schema)
    with pytest.raises(ContractError, match="columns"):
        data.read_forecast(forecast)


def test_a_forecast_file_under_the_wrong_name_or_not_parquet(forecast):
    moved = forecast.with_name("2026-11-27.parquet")
    forecast.rename(moved)
    with pytest.raises(ContractError, match="holds forecast_date 2026-11-26"):
        data.read_forecast(moved)
    moved.write_bytes(b"not parquet")
    with pytest.raises(ContractError, match="not a readable parquet file"):
        data.read_forecast(moved)


def test_forecast_paths_by_date(tmp_path, forecast):
    assert list(data.forecast_paths(tmp_path)) == [DAY]
    (forecast.parent / "notes.parquet").write_bytes(b"")
    with pytest.raises(ContractError, match="not a forecasts/<YYYY-MM-DD>.parquet name"):
        data.forecast_paths(tmp_path)


def test_manifests_and_their_files(tmp_path):
    root = live_bucket(tmp_path, DAY, DAY + timedelta(days=1)).root
    manifest = data.manifest_of(root, DAY)
    assert manifest["last_final_label_date"] == "2026-11-23"
    assert data.manifest_of(root, DAY - timedelta(days=5)) is None
    labels = data.read_labels(root, manifest)
    assert list(labels.columns) == ["unit", "date", "label"]
    assert labels["date"].iloc[0] == date(2024, 1, 1)
    assert set(labels["label"]) <= {0, 1}

    misnamed = root / "manifests" / "2026-11-20.json"
    misnamed.write_text((root / "manifests" / f"{DAY}.json").read_text())
    with pytest.raises(ContractError, match="says as_of 2026-11-26"):
        data.manifest_of(root, date(2026, 11, 20))

    path = local_path(root, manifest["files"]["features"]["content_path"])
    path.unlink()
    with pytest.raises(ContractError, match="was not downloaded"):
        data.manifest_file(root, manifest, "features")


def test_null_labels_are_left_out(tmp_path):
    root = live_bucket(tmp_path, DAY, DAY, label=lambda unit, day: None if day.year == 2024 else 1).root
    labels = data.read_labels(root, data.manifest_of(root, DAY - timedelta(days=1)))
    assert labels["date"].min() == date(2025, 1, 1)
    assert set(labels["label"]) == {1}


def test_local_path_stays_in_the_bucket(tmp_path):
    assert local_path(tmp_path, "gs://boston-resilience-twin-data/dvc/files/md5/ab/cd") == tmp_path / "dvc/files/md5/ab/cd"
    for uri in ("gs://another-bucket/x", "gs://boston-resilience-twin-data/../x", "/etc/passwd"):
        with pytest.raises(ContractError):
            local_path(tmp_path, uri)


def test_the_data_version_of_the_shared_fixture_manifest():
    """The one fixture manifest every contract's data_version comes from (docs/contracts/fixtures/manifests):
    "sha256:" + the sha256 of its stored bytes, as .github/scripts/pull_training_data.py computes it (#214)."""
    manifests = FIXTURES / "manifests"
    expected = (manifests / "data_version.txt").read_text(encoding="utf-8").strip()
    assert data.data_version(manifests / "2026-11-25.json") == expected
    assert data.data_version(manifests / "latest.json") == expected
    forecast = data.read_forecast(FIXTURES / "forecasts" / "2026-11-26.parquet")
    assert forecast["data_version"].iloc[0] == expected and str(forecast["as_of"].iloc[0]) == "2026-11-25"


def test_the_day_level_inputs():
    """One value per day for all 24 neighborhoods: the calendar, the alerts, the weather and the tide."""
    assert data.day_level_inputs() == [
        "day_of_week", "month", "day_of_year", "alert_snow_ice_count", "alert_snow_ice_warning",
        "alert_tree_count", "alert_tree_warning", "alert_flooding_count", "alert_flooding_warning",
        "wx_precip_mm", "wx_snowfall_mm", "wx_tmax_c", "wx_tmin_c", "wx_gust_max_ms", "tide_pred_max_m"]
    assert set(data.input_groups().values()) == {"calendar", "311", "alerts", "static", "weather", "tides"}


def test_the_committed_config_files():
    assert len(data.model_inputs()) == 31
    groups = data.poverty_groups()
    assert len(groups) == 24 and groups["Harbor Islands"] == "ungrouped"
    assert set(groups.values()) == {*data.GROUPS, "ungrouped"}
    assert json.loads(repo_file("metric-names.json").read_text())["contract"] == "metric-names/v1"
    with pytest.raises(KeyError):
        repo_file("nothing.csv")
