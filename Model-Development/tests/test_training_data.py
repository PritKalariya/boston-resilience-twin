"""Tests for the training table and its splits (#106, ADR-003, ADR-027) and the split policy (#168)."""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import training_helpers as H  # noqa: E402  (also puts Model-Development/scripts on sys.path)
import training_data as D  # noqa: E402


# --- settings --------------------------------------------------------------


def test_the_committed_settings_load_with_the_adr_003_splits():
    settings = D.load_settings()
    assert {split: (first.date().isoformat(), last.date().isoformat()) for split, (first, last) in settings.splits.items()} == {
        "train": ("2015-01-01", "2023-12-31"),
        "validation": ("2024-01-01", "2024-12-31"),
        "test": ("2025-01-01", "2026-06-30"),
    }
    assert settings.down_weight_years == (2020, 2021) and settings.down_weight == 0.5
    assert settings.inner_fold_years == (2019, 2022, 2023) and settings.missing_gap_max_points == 10
    assert settings.forecast_inputs == ("wx_precip_mm", "wx_snowfall_mm", "wx_tmax_c", "wx_tmin_c", "wx_gust_max_ms")
    assert settings.model_params == D.ROOT / "Model-Development" / "config" / "model_params.yaml"
    assert settings.tuned_params == D.ROOT / "Model-Development" / "config" / "tuned_params.yaml"
    assert settings.mlflow_store == D.ROOT / "Model-Development" / "mlruns"
    assert settings.mlflow_experiment == "model-training"
    assert settings.reports_dir == D.ROOT / "Model-Development" / "reports"
    assert settings.candidates == ("logreg", "xgboost", "lightgbm")
    assert settings.slices == D.ROOT / "Model-Development" / "config" / "slices.csv"
    assert (settings.bootstrap_resamples, settings.bootstrap_seed) == (1000, 0)
    assert settings.threshold_rule == "validation_f1_max"
    assert (settings.seasonal_years, settings.seasonal_half_width_days, settings.seasonal_min_days) == (3, 14, 20)
    assert settings.labels == D.ROOT / "Data-Pipeline" / "data" / "processed" / "labels.parquet"


@pytest.mark.parametrize("changes, message", [
    ({"validation_start": "2023-12-31"}, "must come after train_end"),
    ({"test_start": "2024-12-31"}, "must come after validation_end"),
    ({"test_end": "2024-12-31"}, "is before test_start"),
    ({"train_start": "2015-13-01"}, "train_start must be a date"),
    ({"down_weight": "0"}, "down_weight must be above 0"),
    ({"down_weight": "1.5"}, "down_weight must be above 0"),
    ({"down_weight": "half"}, "down_weight must be above 0"),
    ({"down_weight_years": "2020;2024"}, "2024 is outside the train window"),
    ({"down_weight_years": "2020;x"}, "down_weight_years must be a whole number"),
    ({"inner_fold_years": ""}, "inner_fold_years needs at least one year"),
    ({"inner_fold_years": "2019;x"}, "inner_fold_years must be a whole number"),
    ({"inner_fold_years": "2019;2024"}, "inner_fold_years: 2024 is outside the train window"),
    ({"inner_fold_years": "2015;2019"}, "inner_fold_years: 2015 has no train day before it"),
    ({"inner_fold_years": "2019;2020"}, "inner_fold_years: 2020 is down-weighted"),
    ({"inner_fold_years": "2023;2019"}, "inner_fold_years must increase with no year twice"),
    ({"inner_fold_years": "2019;2019"}, "inner_fold_years must increase with no year twice"),
    ({"train_end": "2023-06-30", "validation_start": "2023-07-01"},
     "inner_fold_years: 2023 is not a whole year inside the train window, which ends on 2023-06-30"),
    ({"split_policy": "sliding"}, "split_policy must be one of"),
    ({"split_policy": ""}, "split_policy must be one of"),
    ({"rolling_test_days": "0"}, "rolling_test_days must be a whole number of 1 or more"),
    ({"rolling_validation_days": "a year"}, "rolling_validation_days must be a whole number of 1 or more"),
    ({"split_policy": None}, "missing setting(s)"),
    ({"forecast_inputs": "wx_tmin_c;wx_tmin_c"}, "forecast_inputs names an input twice"),
    ({"missing_gap_max_points": "-1"}, "missing_gap_max_points must be a number from 0 to 100"),
    ({"missing_gap_max_points": "101"}, "missing_gap_max_points must be a number from 0 to 100"),
    ({"missing_gap_max_points": "ten"}, "missing_gap_max_points must be a number from 0 to 100"),
    ({"model_params": ""}, "model_params needs a path"),
    ({"tuned_params": ""}, "tuned_params needs a path"),
    ({"mlflow_store": ""}, "mlflow_store needs a path"),
    ({"mlflow_experiment": ""}, "mlflow_experiment needs a name"),
    ({"candidates": ""}, "candidates needs at least one model name"),
    ({"candidates": "logreg;xgboost;logreg"}, "candidates names a model twice"),
    ({"reports_dir": ""}, "reports_dir needs a path"),
    ({"bootstrap_resamples": "50"}, "bootstrap_resamples must be a whole number of 100 or more"),
    ({"bootstrap_seed": "-1"}, "bootstrap_seed must be a whole number of 0 or more"),
    ({"threshold_rule": "fixed_half"}, "threshold_rule must be one of"),
    ({"seasonal_years": "0"}, "seasonal_years must be a whole number of 1 or more"),
    ({"seasonal_min_days": "88"}, "more than the window's 87 days"),
    ({"labels": ""}, "labels needs a path"),
    ({"runs_dir": None}, "missing setting(s)"),
    ({"extra_setting": "1"}, "unknown setting(s)"),
])
def test_a_bad_setting_is_refused_by_name(tmp_path, changes, message):
    config = H.write_repo(tmp_path, **changes)
    with pytest.raises(D.SettingsError, match=message.replace("(", r"\(").replace(")", r"\)")):
        D.load_settings(config)


def test_an_empty_down_weight_list_means_no_down_weighting(tmp_path):
    assert D.load_settings(H.write_repo(tmp_path, down_weight_years="")).down_weight_years == ()


def test_a_bad_header_or_a_repeated_setting_is_refused(tmp_path):
    config = tmp_path / "training.csv"
    config.write_text("name,value\nlabels,x\n", encoding="utf-8")
    with pytest.raises(D.SettingsError, match="header"):
        D.load_settings(config)
    config.write_text("setting,value\nlabels,a\nlabels,b\n", encoding="utf-8")
    with pytest.raises(D.SettingsError, match="duplicated"):
        D.load_settings(config)


# --- the split policy (#168) -------------------------------------------------


def _days(splits):
    return {split: (first.date().isoformat(), last.date().isoformat()) for split, (first, last) in splits.items()}


FIXED = {"train": ("2015-01-01", "2023-12-31"), "validation": ("2024-01-01", "2024-12-31"),
         "test": ("2025-01-01", "2026-06-30")}


def test_a_run_from_the_git_dvc_lock_keeps_the_fixed_windows():
    committed = H.committed_settings()
    assert (committed["split_policy"], committed["rolling_test_days"], committed["rolling_validation_days"]) == (
        "rolling", "30", "365")
    settings = D.load_settings()  # no manifest: the reference backtest
    assert _days(settings.splits) == FIXED
    assert settings.split_policy == "fixed" and settings.manifest is None


def test_a_run_given_the_d5_manifest_rolls_its_windows_from_the_last_final_label_date():
    settings = D.load_settings(manifest=H.FIXTURE_MANIFEST)  # as_of 2026-11-25, last final label day 2026-11-22
    assert _days(settings.splits) == {"train": ("2015-01-01", "2025-10-23"),
                                      "validation": ("2025-10-24", "2026-10-23"),
                                      "test": ("2026-10-24", "2026-11-22")}
    (test_first, test_last), (validation_first, validation_last) = settings.splits["test"], settings.splits["validation"]
    assert (test_last - test_first).days + 1 == 30 and (validation_last - validation_first).days + 1 == 365
    assert settings.split_policy == "rolling"
    assert settings.manifest == {"as_of": "2026-11-25", "last_final_label_date": "2026-11-22",
                                 "sha256": "sha256:" + hashlib.sha256(H.FIXTURE_MANIFEST.read_bytes()).hexdigest(),
                                 "files": {"labels": {"md5": "e5d138e757d082a0702353761a4d4a3a", "size_bytes": 3150976},
                                           "features": {"md5": "41b7640ca7f5feb4b27f3c38437a6546",
                                                        "size_bytes": 11534336}}}
    assert settings.inner_fold_years == (2019, 2022, 2023) and settings.down_weight_years == (2020, 2021)


def test_split_policy_fixed_keeps_training_csv_dates_even_with_a_manifest(tmp_path):
    settings = D.load_settings(H.write_repo(tmp_path, split_policy="fixed"), manifest=H.write_manifest(tmp_path))
    assert _days(settings.splits) == FIXED
    assert settings.split_policy == "fixed" and settings.manifest["last_final_label_date"] == "2026-09-28"


@pytest.mark.parametrize("fields, message", [
    ({"contract": "manifest/v2"}, "manifest.json is not a manifest/v1 data manifest"),
    ({"contract": None}, "manifest.json is not a manifest/v1 data manifest"),
    ({"as_of": "2026-13-01"}, "manifest.json as_of must be a date as YYYY-MM-DD"),
    ({"last_final_label_date": None}, "manifest.json last_final_label_date must be a date as YYYY-MM-DD"),
    ({"last_final_label_date": "2026-09-30"}, "last_final_label_date 2026-09-30 must be at least 2 days before "
                                              "as_of 2026-10-01"),
])
def test_a_manifest_that_breaks_the_contract_is_refused(tmp_path, fields, message):
    with pytest.raises(D.SettingsError, match=message):
        D.load_settings(manifest=H.write_manifest(tmp_path, **fields))


MD5 = "e5d138e757d082a0702353761a4d4a3a"


@pytest.mark.parametrize("entry", [None, {"md5": MD5}, {"md5": "short", "size_bytes": 1},
                                   {"md5": MD5.upper(), "size_bytes": 1}, {"md5": MD5, "size_bytes": True},
                                   {"md5": MD5, "size_bytes": 0}, {"md5": MD5, "size_bytes": -5},
                                   {"md5": MD5, "size_bytes": 1.5}])
def test_a_manifest_whose_training_files_lack_an_md5_or_a_size_is_refused(tmp_path, entry):
    files = json.loads(H.FIXTURE_MANIFEST.read_text(encoding="utf-8"))["files"]
    files["labels"] = entry
    if entry is None:
        del files["labels"]
    with pytest.raises(D.SettingsError, match="files.labels needs an md5 of 32 lowercase hex and a positive size_bytes"):
        D.load_settings(manifest=H.write_manifest(tmp_path, files=files))


def test_the_run_data_version_is_the_manifests_sha256_or_the_git_dvc_locks(tmp_path):
    config, manifest = H.write_repo(tmp_path), H.write_manifest(tmp_path)
    given, without = D.load_settings(config, manifest=manifest), D.load_settings(config)
    assert D.run_data_version(given) == "sha256:" + hashlib.sha256(manifest.read_bytes()).hexdigest()
    assert D.run_data_version(without) == D.data_version(without.dvc_lock) != D.run_data_version(given)
    fixed = D.load_settings(H.write_repo(tmp_path, split_policy="fixed"), manifest=manifest)
    assert D.run_data_version(fixed) == D.run_data_version(given)  # the data is the manifest's whatever the windows


def test_the_run_data_version_of_the_shared_fixture_manifest_is_its_data_version_txt(tmp_path):
    # The same fixture and data_version.txt that Monitoring's test reads (#212), so a model's training data
    # version and a forecast's live one are computed the same way.
    expected = (H.FIXTURE_MANIFEST.parent / "data_version.txt").read_text(encoding="utf-8").strip()
    settings = D.load_settings(H.write_repo(tmp_path), manifest=H.FIXTURE_MANIFEST)
    assert D.run_data_version(settings) == expected


def test_a_file_that_is_not_a_manifest_is_refused(tmp_path):
    for text, message in [("not json", "cannot read the data manifest"),
                          ("[1, 2]", "is not a manifest/v1 data manifest")]:
        path = tmp_path / "manifest.json"
        path.write_text(text, encoding="utf-8")
        with pytest.raises(D.SettingsError, match=message):
            D.load_settings(manifest=path)
    with pytest.raises(D.SettingsError, match="cannot read the data manifest"):
        D.load_settings(manifest=tmp_path / "missing.json")


@pytest.mark.parametrize("validation_days, message", [
    ("1000", "inner_fold_years: 2023 is not a whole year inside the train window, which ends on 2023-12-03"),
    ("2200", "down_weight_years: 2021 is outside the train window"),
    ("5000", "the rolling windows leave no train day"),
])
def test_rolling_windows_that_cut_the_fold_or_down_weighted_years_are_refused(tmp_path, validation_days, message):
    config = H.write_repo(tmp_path, rolling_validation_days=validation_days)
    with pytest.raises(D.SettingsError, match=message):
        D.load_settings(config, manifest=H.write_manifest(tmp_path))  # test 2026-08-30 to 09-28


def test_a_rolling_table_leaves_out_the_provisional_days_and_fills_every_split(tmp_path):
    settings = D.load_settings(H.write_repo(tmp_path), manifest=H.write_manifest(tmp_path))
    assert _days(settings.splits) == {"train": ("2015-01-01", "2025-08-29"),
                                      "validation": ("2025-08-30", "2026-08-29"),
                                      "test": ("2026-08-30", "2026-09-28")}
    table, counts = D.load_table(settings)  # load_table runs check_splits on the rolling windows
    assert table["date"].max() == pd.Timestamp("2026-09-28")  # 09-29 and 09-30 are provisional
    assert counts["outside every split dropped"] == 2 * 2  # two units, two provisional days
    for split, days in (("train", None), ("validation", 365), ("test", 30)):
        rows = table[table["split"] == split]
        assert len(rows) > 0 and counts[f"{split} rows"] == len(rows)
        if days:
            assert rows["date"].nunique() == days
    train = table[table["split"] == "train"]
    assert train["date"].max() == pd.Timestamp("2025-08-29") and train["date"].dt.year.isin([2024, 2025]).any()


def test_a_rolling_run_whose_labels_end_before_the_manifests_last_final_day_fails(tmp_path):
    labels = H.make_labels(last="2026-11-19")  # three days before D5's last final label day, 2026-11-22
    settings = D.load_settings(H.write_repo(tmp_path, label_frame=labels), manifest=H.FIXTURE_MANIFEST)
    with pytest.raises(ValueError, match="the labels' newest labeled day is 2026-11-19, before 2026-11-22, the last "
                                         "final label day of the manifest of 2026-11-25: test would end early"):
        D.load_table(settings)  # without the guard, test would hold 27 of its 30 days and nothing would say so
    fixed = D.load_settings(H.write_repo(tmp_path, label_frame=labels, split_policy="fixed"),
                            manifest=H.FIXTURE_MANIFEST)
    assert D.load_table(fixed)[0]["date"].max() == pd.Timestamp("2026-06-30")  # the fixed dates need no manifest day


def test_a_rolling_run_whose_labels_reach_the_manifests_last_final_day_keeps_all_30_test_days(tmp_path):
    labels = H.make_labels(last="2026-11-22")  # D5's last final label day, the boundary
    table, _ = D.load_table(D.load_settings(H.write_repo(tmp_path, label_frame=labels), manifest=H.FIXTURE_MANIFEST))
    test = table[table["split"] == "test"]
    assert (test["date"].min(), test["date"].max()) == (pd.Timestamp("2026-10-24"), pd.Timestamp("2026-11-22"))
    assert test["date"].nunique() == 30


def test_the_windows_note_says_where_the_windows_came_from(tmp_path):
    assert D.windows_note(D.load_settings()) == (
        "windows (fixed, training.csv's dates): train 2015-01-01 to 2023-12-31; validation 2024-01-01 to "
        "2024-12-31; test 2025-01-01 to 2026-06-30")
    rolling = D.windows_note(D.load_settings(manifest=H.FIXTURE_MANIFEST))
    assert rolling.startswith("windows (rolling, from the manifest of 2026-11-25 (last final label day 2026-11-22)): "
                              "train 2015-01-01 to 2025-10-23;")
    fixed = D.windows_note(D.load_settings(H.write_repo(tmp_path, split_policy="fixed"),
                                           manifest=H.write_manifest(tmp_path)))
    assert "split_policy is fixed, so the manifest of 2026-10-01 sets none" in fixed


# --- splits ----------------------------------------------------------------


def test_each_boundary_day_falls_in_exactly_one_split():
    splits = D.load_settings().splits
    days = pd.Series(pd.to_datetime(["2014-12-31", "2015-01-01", "2023-12-31", "2024-01-01", "2024-12-31",
                                      "2025-01-01", "2026-06-30", "2026-07-01"]))
    assert D.split_of(days, splits).tolist() == ["", "train", "train", "validation", "validation",
                                                  "test", "test", ""]


def test_no_row_crosses_splits(tmp_path):
    settings = D.load_settings(H.write_repo(tmp_path))
    table, _ = D.load_table(settings)
    assert set(table["split"]) == set(D.SPLITS)
    assert not table.duplicated(["unit", "date"]).any()
    for split, (first, last) in settings.splits.items():
        days = table.loc[table["split"] == split, "date"]
        assert days.min() >= first and days.max() <= last
    keys = {split: set(map(tuple, table.loc[table["split"] == split, ["unit", "date"]].to_numpy()))
            for split in D.SPLITS}
    assert not (keys["train"] & keys["validation"]) and not (keys["validation"] & keys["test"])
    assert not (keys["train"] & keys["test"])


def test_check_splits_catches_a_row_in_the_wrong_split(tmp_path):
    settings = D.load_settings(H.write_repo(tmp_path))
    table, _ = D.load_table(settings)
    table.loc[table.index[table["split"] == "validation"][0], "split"] = "train"
    with pytest.raises(ValueError, match="in the wrong split"):
        D.check_splits(table, settings.splits)


def test_check_splits_catches_a_day_in_two_splits(tmp_path):
    settings = D.load_settings(H.write_repo(tmp_path))
    table, _ = D.load_table(settings)
    doubled = pd.concat([table, table[table["split"] == "test"].head(1)], ignore_index=True)
    with pytest.raises(ValueError, match="appear twice"):
        D.check_splits(doubled, settings.splits)


# --- the table -------------------------------------------------------------


def test_the_table_keeps_labeled_days_in_a_split_and_down_weights_2020_and_2021(tmp_path):
    table, counts = D.load_table(D.load_settings(H.write_repo(tmp_path)))
    assert list(table.columns) == ["unit", "date", "split", "label", "weight", "scored", "day_of_week"]
    assert table["scored"].all() and counts["validation days not scored"] == counts["test rows not scored"] == 0
    assert D.unscored_note(counts, "validation") is None
    assert counts["unlabeled dropped"] == 12  # 6 days per unit with no baseline
    live = pd.date_range("2026-07-01", "2026-09-30")
    assert counts["outside every split dropped"] == 2 * len(live)
    assert table["label"].dtype == "int8" and set(table["label"]) == {0, 1}
    down = (table["split"] == "train") & table["date"].dt.year.isin([2020, 2021])
    assert (table.loc[down, "weight"] == 0.5).all() and (table.loc[~down, "weight"] == 1.0).all()
    assert counts["down-weighted train rows"] == int(down.sum()) > 0
    assert counts["validation surges"] == int(table.loc[table["split"] == "validation", "label"].sum()) > 0


def test_the_inputs_are_every_column_but_the_row_columns(tmp_path):
    table, _ = D.load_table(D.load_settings(H.write_repo(tmp_path)))
    assert D.input_columns(table) == ["day_of_week"]
    assert D.input_columns(table.assign(extra=1.0)) == ["day_of_week", "extra"]


def _sometimes_missing_in_train(tmp_path):
    """The table with day_of_week missing on 1 train row in 100, so it is an input missing in train."""
    table, _ = D.load_table(D.load_settings(H.write_repo(tmp_path)))
    train = table.index[table["split"] == "train"]
    table.loc[train[::100], "day_of_week"] = float("nan")
    return table


def test_an_input_missing_far_more_often_outside_train_is_refused(tmp_path):
    table = _sometimes_missing_in_train(tmp_path)
    validation = table.index[table["split"] == "validation"]
    table.loc[validation[: len(validation) // 2], "day_of_week"] = float("nan")
    with pytest.raises(ValueError, match="1 input\\(s\\) differ in missing share between train and validation by "
                                         "more than missing_gap_max_points \\(10\\), worst day_of_week: missing on "
                                         "50.0% of validation rows against 1.0% of train rows"):
        D.check_missing_gaps(table, ["day_of_week"], 10)
    D.check_missing_gaps(table, ["day_of_week"], 50)  # a gap within the limit passes


def test_a_test_split_gap_is_refused_too_and_small_gaps_pass(tmp_path):
    table = _sometimes_missing_in_train(tmp_path)
    test = table.index[table["split"] == "test"]
    table.loc[test[: len(test) // 20], "day_of_week"] = float("nan")  # 5 percent of test
    D.check_missing_gaps(table, ["day_of_week"], 10)
    table.loc[test[: len(test) // 4], "day_of_week"] = float("nan")  # 25 percent of test
    with pytest.raises(ValueError, match="between train and test"):
        D.check_missing_gaps(table, ["day_of_week"], 10)


def test_an_input_never_missing_in_train_may_not_miss_one_scored_row(tmp_path):
    table, _ = D.load_table(D.load_settings(H.write_repo(tmp_path)))
    days = table.index[table["date"].isin(pd.to_datetime(["2025-03-02", "2025-03-09"]))]
    table.loc[days, "day_of_week"] = float("nan")  # 4 test rows, far under the 10-point share limit
    with pytest.raises(ValueError, match="1 input\\(s\\) never missing in train are missing on scored test rows, "
                                         "first day_of_week: on 2 days from 2025-03-02 to 2025-03-09; fill the gap, "
                                         "or name the input in forecast_inputs if those days have no forecast"):
        D.check_missing_gaps(table, ["day_of_week"], 10)
    table.loc[days, "scored"] = False  # unscored days are never checked
    D.check_missing_gaps(table, ["day_of_week"], 10)


def test_a_validation_day_with_no_forecast_stays_in_the_table_unscored(tmp_path):
    table, counts = D.load_table(D.load_settings(H.forecast_repo(tmp_path)))
    unscored = table[~table["scored"]]
    assert sorted(unscored["date"].dt.date.astype(str).unique()) == ["2024-01-01", "2024-01-02", "2024-01-03"]
    assert set(unscored["split"]) == {"validation"} and len(unscored) == 6 and unscored["label"].notna().all()
    assert table.loc[table["date"] == "2021-05-05", "scored"].all()  # a train day is always fit on
    assert (counts["validation rows not scored"], counts["validation days not scored"]) == (6, 3)
    assert counts["validation days not scored, first and last"] == ["2024-01-01", "2024-01-03"]
    assert counts["test days not scored, first and last"] is None
    assert D.unscored_note(counts, "validation") == ("validation: 3 days not scored (6 rows, no day-before "
                                                     "forecast), 2024-01-01 to 2024-01-03")
    D.check_missing_gaps(table, D.input_columns(table), 10)  # the gaps are all on unscored rows


def test_a_forecast_input_that_is_not_a_model_input_is_refused(tmp_path):
    settings = D.load_settings(H.forecast_repo(tmp_path, forecast_inputs="wx_tmin_c;wx_gust"))
    with pytest.raises(ValueError, match="forecast_inputs names \\['wx_gust'\\], not model inputs in feature_catalog.csv"):
        D.load_table(settings)


def test_only_the_catalog_model_inputs_are_kept():
    assert D.model_inputs(D.load_settings().feature_catalog)[:3] == ["day_of_week", "month", "day_of_year"]


def test_a_catalog_with_no_model_input_is_refused(tmp_path):
    catalog = tmp_path / "catalog.csv"
    catalog.write_text("feature,use_in_model\nunit,no\n", encoding="utf-8")
    with pytest.raises(ValueError, match="marks no feature"):
        D.model_inputs(catalog)
    catalog.write_text("feature,model\nunit,no\n", encoding="utf-8")
    with pytest.raises(ValueError, match="missing columns"):
        D.model_inputs(catalog)


def _broken(kind):
    labels = H.make_labels(first="2023-01-01", last="2025-03-31")
    features = H.make_features(labels)
    if kind == "empty labels":
        labels = labels.head(0)
    elif kind == "no surge column":
        labels = labels.drop(columns="surge")
    elif kind == "no model input":
        features = features.drop(columns="day_of_week")
    elif kind == "unparseable date":
        labels["date"] = labels["date"].dt.strftime("%Y-%m-%d").astype(object)
        labels.loc[3, "date"] = "2024-02-30"
    elif kind == "a time of day":
        labels.loc[3, "date"] = labels.loc[3, "date"] + pd.Timedelta(hours=6)
    elif kind == "a repeated day":
        labels = pd.concat([labels, labels.head(1)], ignore_index=True)
    elif kind == "keys disagree":
        features = features.iloc[1:]
    return labels, features


@pytest.mark.parametrize("kind, message", [
    ("empty labels", "has no rows"),
    ("no surge column", r"missing columns: \['surge'\]"),
    ("no model input", r"missing columns: \['day_of_week'\]"),
    ("unparseable date", "does not parse"),
    ("a time of day", "whole days"),
    ("a repeated day", "repeat a neighborhood-day"),
    ("keys disagree", "labels and features disagree on 1 neighborhood-days"),
])
def test_empty_and_malformed_inputs_are_refused_by_name(tmp_path, kind, message):
    labels, features = _broken(kind)
    settings = D.load_settings(H.write_repo(tmp_path, label_frame=labels, feature_frame=features))
    with pytest.raises(ValueError, match=message):
        D.load_table(settings)


def test_a_table_with_no_labeled_day_in_any_split_is_refused(tmp_path):
    labels = H.make_labels(first="2026-08-01", last="2026-09-30")  # only live days
    with pytest.raises(ValueError, match="no labeled row falls in any split"):
        D.load_table(D.load_settings(H.write_repo(tmp_path, label_frame=labels)))


# --- data version ----------------------------------------------------------


def test_the_data_version_ignores_line_endings_but_not_content(tmp_path):
    lf, crlf, other = tmp_path / "lf.lock", tmp_path / "crlf.lock", tmp_path / "other.lock"
    lf.write_bytes(b"schema: '2.0'\nstages: {}\n")
    crlf.write_bytes(b"schema: '2.0'\r\nstages: {}\r\n")
    other.write_bytes(b"schema: '2.0'\nstages: {a: 1}\n")
    assert D.data_version(lf) == D.data_version(crlf)
    assert D.data_version(lf) != D.data_version(other)
    assert D.data_version(lf).startswith("sha256:") and len(D.data_version(lf)) == len("sha256:") + 64
