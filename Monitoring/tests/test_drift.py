"""monitoring.drift (#169): the date windows, Evidently's report on a synthetic bucket, the no-data and
untested-column paths, and the command."""

from __future__ import annotations

import json
from datetime import date, timedelta

import pytest
from builders import RUN_ID, live_bucket, model_folder

from monitoring import data, drift
from monitoring.contracts import ContractError

TODAY = date(2026, 12, 3)
FIRST, LAST = date(2026, 11, 1), date(2026, 12, 2)
WEATHER = ["wx_precip_mm", "wx_snowfall_mm", "wx_tmax_c", "wx_tmin_c", "wx_gust_max_ms"]


@pytest.fixture(scope="module")
def served(tmp_path_factory):
    return model_folder(tmp_path_factory.mktemp("model"))


@pytest.fixture(scope="module")
def shifted(tmp_path_factory):
    """The live weather inputs run 5 higher than every reference year's."""
    return live_bucket(tmp_path_factory.mktemp("shifted"), FIRST, LAST, live_shift=5.0).root


def test_the_current_dates_are_the_last_fourteen():
    days = drift.current_dates(date(2026, 12, 2))
    assert (days[0], days[-1], len(days)) == (date(2026, 11, 19), date(2026, 12, 2), 14)


def test_the_reference_dates_are_the_same_dates_from_2024_on():
    assert drift.reference_dates([date(2026, 3, 1)]) == [date(2024, 3, 1), date(2025, 3, 1)]
    assert drift.reference_dates([date(2028, 2, 29)]) == [date(2024, 2, 29)]  # not in 2025, 2026 or 2027
    assert drift.reference_dates([date(2024, 6, 1)]) == []


def test_shifted_weather_is_drift(shifted, served):
    content, snapshot = drift.drift(shifted, TODAY, served)
    assert snapshot is not None
    assert set(WEATHER) <= set(content["drifted_features"])
    assert content["share"] == {"value": round(len(content["drifted_features"]) / 31, 4), "reason": None}
    assert content["drifted_features"] == [n for n in data.model_inputs() if n in content["drifted_features"]]
    assert content["current"] == {"first": "2026-11-19", "last": "2026-12-02", "rows": 14 * 24,
                                  "dates_without_rows": []}
    assert content["reference"] == {"first_year": 2024, "dates": 28, "rows": 28 * 24, "features_manifest": "2026-12-01"}
    prediction = content["prediction_drift"]
    assert isinstance(prediction["detected"], bool) and isinstance(prediction["score"], float)
    assert prediction["method"]
    assert content["model"] == {"run_id": RUN_ID, "threshold": 0.3}
    assert content["untested_features"] == []


def test_same_weather_is_not_weather_drift(tmp_path, served):
    content, _ = drift.drift(live_bucket(tmp_path, FIRST, LAST).root, TODAY, served)
    assert not set(WEATHER) & set(content["drifted_features"])


def test_an_empty_column_is_untested_not_drifted(tmp_path, served):
    root = live_bucket(tmp_path, FIRST, LAST, live_shift=5.0, blank=("wx_tmax_c",)).root
    content, _ = drift.drift(root, TODAY, served)
    assert content["untested_features"] == ["wx_tmax_c"]
    assert "wx_tmax_c" not in content["drifted_features"]
    assert content["share"]["value"] == round(len(content["drifted_features"]) / 31, 4)


def test_evenings_without_a_manifest_have_no_current_rows(tmp_path, served):
    skipped = (date(2026, 11, 29), date(2026, 11, 30))
    content, _ = drift.drift(live_bucket(tmp_path, FIRST, LAST, skip_manifests=skipped).root, TODAY, served)
    assert content["current"]["dates_without_rows"] == ["2026-11-30", "2026-12-01"]
    assert content["current"]["rows"] == 12 * 24


def test_no_current_rows_is_no_data(tmp_path):
    evenings = tuple(LAST - timedelta(days=n) for n in range(1, 15))
    content, snapshot = drift.drift(live_bucket(tmp_path, FIRST, LAST, skip_manifests=evenings).root, TODAY,
                                    tmp_path / "no-model")
    assert snapshot is None
    assert content["share"] == {"value": None, "reason": "no data"}
    assert content["drifted_features"] == []
    assert content["prediction_drift"] == {"detected": False, "score": None, "method": "not run"}
    assert content["why_no_data"] == "no current rows to compare"


def test_no_reference_rows_is_no_data(tmp_path, monkeypatch):
    monkeypatch.setattr(drift, "REFERENCE_FIRST_YEAR", 2027)
    monkeypatch.setattr(drift, "reference_dates", lambda days: [])
    content, snapshot = drift.drift(live_bucket(tmp_path, FIRST, date(2026, 11, 3)).root, TODAY, tmp_path)
    assert snapshot is None
    assert content["why_no_data"] == "no reference rows to compare"


def test_skipped_without_a_manifest_or_a_forecast(bucket, tmp_path):
    assert "no manifest" in drift.drift(bucket, TODAY, tmp_path)[0]["skipped"]
    root = live_bucket(tmp_path / "b", FIRST, date(2026, 11, 3)).root
    for path in (root / "forecasts").glob("*.parquet"):
        path.unlink()
    assert drift.drift(root, TODAY, tmp_path) == ({"skipped": "no forecast file in the bucket yet"}, None)


def test_a_count_that_disagrees_with_evidently_fails():
    class Snapshot:
        def dict(self):
            return {"metrics": [{"id": "m", "config": {"type": "evidently:metric_v2:DriftedColumnsCount"},
                                 "value": {"count": 2, "share": 0.5}}], "tests": []}

    with pytest.raises(ContractError, match="Evidently counted 2"):
        drift.read_results(Snapshot(), ["a", "b"])


def test_the_command_writes_the_json_and_the_report(shifted, served, tmp_path, capsys):
    out = tmp_path / "out"
    args = ["--bucket", str(shifted), "--today", "2026-12-03", "--model", str(served), "--out", str(out)]
    assert drift.main(args) == 0
    assert capsys.readouterr().out.startswith("drift: 336 current rows against 672 reference rows; share ")
    assert json.loads((out / "drift.json").read_text())["share"]["reason"] is None
    assert (out / "drift.html").read_text().lstrip().lower().startswith("<!doctype html>")


def test_the_command_on_an_empty_bucket_and_a_wrong_model(bucket, shifted, tmp_path, capsys):
    assert drift.main(["--bucket", str(bucket), "--today", "2026-12-03", "--model", str(tmp_path),
                       "--out", str(tmp_path / "a")]) == 0
    assert "compared nothing" in capsys.readouterr().out
    assert not (tmp_path / "a" / "drift.html").exists()
    assert drift.main(["--bucket", str(shifted), "--today", "2026-12-03", "--model", str(tmp_path / "none"),
                       "--out", str(tmp_path / "b")]) == 2
    assert "drift failed: " in capsys.readouterr().err
