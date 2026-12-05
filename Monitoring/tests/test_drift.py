"""monitoring.drift (#169): the date windows, Evidently's report on a synthetic bucket, the no-data and
untested-column paths, and the command."""

from __future__ import annotations

import json
from datetime import date, timedelta

import pytest
import numpy as np
import pandas as pd
from builders import RUN_ID, live_bucket, model_folder

from monitoring import data, drift, grade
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
    assert content["reference"] == {"first_year": 2024, "dates": 28, "rows": 28 * 24, "features_manifest": "2026-12-01",
                                    "probability_rows": 28 * 24, "probability_after": "2023-12-31"}
    assert content["day_level_features"] == data.day_level_inputs()
    prediction = content["prediction_drift"]
    assert isinstance(prediction["detected"], bool) and isinstance(prediction["score"], float)
    assert prediction["method"]
    assert content["model"] == {"run_id": RUN_ID, "threshold": 0.3}
    assert content["untested_features"] == []


def test_same_weather_is_not_weather_drift(tmp_path, served):
    content, _ = drift.drift(live_bucket(tmp_path, FIRST, LAST).root, TODAY, served)
    assert not set(WEATHER) & set(content["drifted_features"])


def test_same_climate_weather_copied_across_24_units_is_not_drift(tmp_path, served):
    """The day-level inputs hold one value per day copied to all 24 units, the same climate every year: none
    reads as drift, and the share keeps all 31 inputs as its denominator. That 24 copies of ordinary
    year-to-year differences would read as drift is test_one_value_per_date_matches_evidently_..."""
    root = live_bucket(tmp_path, FIRST, LAST).root
    content, _ = drift.drift(root, TODAY, served)
    day_level = data.day_level_inputs()
    assert not set(day_level) & set(content["drifted_features"])
    assert content["share"]["value"] == round(len(content["drifted_features"]) / 31, 4)


def test_one_value_per_date_keeps_one_row_per_day():
    frame = pd.DataFrame({"unit": ["b", "a", "a", "b"], "date": [date(2026, 1, 2), date(2026, 1, 2), date(2026, 1, 1),
                                                                     date(2026, 1, 1)],
                          "wx": [np.nan, 3.0, 1.0, 1.0], "ratio": [5.0, 6.0, 7.0, 8.0]})
    out = drift.one_value_per_date(frame, ["wx"])
    assert list(zip(out["unit"], out["date"].astype(str))) == [("a", "2026-01-01"), ("b", "2026-01-01"),
                                                               ("a", "2026-01-02"), ("b", "2026-01-02")]
    assert out["wx"].tolist()[0] == 1.0 and np.isnan(out["wx"].tolist()[1])
    assert out["wx"].tolist()[2] == 3.0 and np.isnan(out["wx"].tolist()[3])
    assert out["ratio"].tolist() == [7.0, 8.0, 6.0, 5.0]  # unit-level columns keep every row


def test_one_value_per_date_matches_evidently_on_one_row_per_date():
    """Evidently drops a missing value before it picks its test, so a blanked column gives the result a frame
    of one row per date gives."""
    rng = np.random.default_rng(1)
    current, reference = rng.normal(5, 3, 14), rng.normal(5, 3, 56)

    def frames(values, copies):
        days = [date(2026, 1, 1) + timedelta(days=n) for n in range(len(values))]
        return pd.DataFrame({"unit": [f"u{k}" for _ in values for k in range(copies)],
                             "date": [d for d in days for _ in range(copies)],
                             "x": np.repeat(values, copies), "probability": 0.0})

    def result(cur, ref):
        return drift.read_results(drift.evidently_report(cur, ref, ["x"], False), ["x"])[0]

    blanked = result(drift.one_value_per_date(frames(current, 24), ["x"]),
                     drift.one_value_per_date(frames(reference, 24), ["x"]))
    assert blanked == result(frames(current, 1), frames(reference, 1)) == []
    assert result(frames(current, 24), frames(reference, 24)) == ["x"]  # the 24 copies read as drift


def test_reference_days_the_served_model_trained_on_are_left_out_of_the_probability_test(tmp_path):
    root = live_bucket(tmp_path / "b", FIRST, LAST).root
    rolling = model_folder(tmp_path / "rolling", train_end=date(2025, 10, 24))  # a rolling retrain (ADR-043)
    content, _ = drift.drift(root, TODAY, rolling)
    assert content["reference"]["probability_rows"] == 14 * 24  # the 2025 dates only
    assert content["reference"]["probability_after"] == "2025-10-24"
    assert content["prediction_drift"]["method"] != "not run"
    assert content["reference"]["rows"] == 28 * 24  # the feature test keeps 2024 too
    late = model_folder(tmp_path / "late", train_end=date(2026, 6, 30))
    content, _ = drift.drift(root, TODAY, late)
    assert content["reference"]["probability_rows"] == 0
    assert content["prediction_drift"] == {"detected": False, "score": None, "method": "not run"}
    assert content["share"]["reason"] is None  # the feature test still ran


def test_a_model_trained_on_the_live_manifest_grades_and_drifts(tmp_path):
    """After a retrain on a manifest the model's training data_version can equal a forecast's live one; neither
    grading nor drift compares the two."""
    root = live_bucket(tmp_path / "b", FIRST, LAST).root
    live = data.read_forecast(root / "forecasts" / f"{LAST}.parquet")["data_version"].iloc[0]
    same = model_folder(tmp_path / "same", data_version=live)
    assert drift.drift(root, TODAY, same)[0]["share"]["reason"] is None
    assert grade.grade(root, TODAY)[0]["data_version"] is not None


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
