"""monitoring.grade (#169): exact counts on a synthetic bucket, the 5-positive rule, the fairness nulls and
the skipped runs."""

from __future__ import annotations

import json
from datetime import date

import pandas as pd
import pytest
from builders import live_bucket, units

from monitoring import data, grade
from monitoring.contracts import ContractError

TODAY = date(2026, 12, 3)
FIRST, LAST = date(2026, 11, 1), date(2026, 12, 2)  # forecast dates; the newest manifest is as_of 2026-12-01
U = units()
# Per day: tp Allston (higher), Back Bay (lower); fp Beacon Hill (lower), Brighton (higher);
# fn Charlestown (lower), Chinatown (higher); the other 18 are true negatives (Harbor Islands among them).
FLAGGED, SURGES = set(U[:4]), set(U[:2]) | set(U[4:6])


def flagged(unit, day):
    return int(unit in FLAGGED)


def surges(unit, day):
    return int(unit in SURGES)


@pytest.fixture(scope="module")
def standard(tmp_path_factory):
    return live_bucket(tmp_path_factory.mktemp("standard"), FIRST, LAST, label=surges, outcome=flagged).root


def test_the_windows_end_on_the_last_final_label_date(standard):
    content, by_date = grade.grade(standard, TODAY)
    w7, w30 = content["windows"]["7d"], content["windows"]["30d"]
    # latest manifest as_of 2026-12-01, last_final_label_date 2026-11-28; today - 2 is 2026-12-01
    assert (w7["start"], w7["end"]) == ("2026-11-22", "2026-11-28")
    assert (w30["start"], w30["end"]) == ("2026-10-30", "2026-11-28")
    assert (w7["positives"], w7["tp"], w7["fp"], w7["fn"]) == (28, 14, 14, 14)
    assert (w30["positives"], w30["tp"], w30["fp"], w30["fn"]) == (56 * 2, 56, 56, 56)  # 28 forecast dates
    for name in ("f1", "precision", "recall"):
        assert w7[name] == {"value": 0.5, "reason": None}
    assert sorted(by_date) == [date(2026, 11, d) for d in range(1, 29)]
    assert content["graded"] == {"labels_manifest": "2026-12-01", "last_final_label_date": "2026-11-28",
                                 "forecast_dates": 28, "rows": 28 * 24, "rows_without_a_label": 0}
    assert content["model_version"] == "3"
    assert content["data_version"] == by_date[date(2026, 11, 28)]["data_version"].iloc[0]


def test_today_minus_two_caps_the_end(standard):
    content, _ = grade.grade(standard, date(2026, 11, 29))
    assert content["windows"]["7d"]["end"] == "2026-11-27"


def test_fairness_per_poverty_group(standard):
    fairness = grade.grade(standard, TODAY)[0]["fairness"]
    higher, lower = fairness["groups"]["higher"], fairness["groups"]["lower"]
    # 28 days; higher has 11 neighborhoods (2 surge each day), lower 12 (2 surge); Harbor Islands is in neither
    assert (higher["positives"], higher["fp"], higher["negatives"]) == (56, 28, 252)
    assert (lower["positives"], lower["fp"], lower["negatives"]) == (56, 28, 280)
    assert higher["recall"] == lower["recall"] == {"value": 0.5, "reason": None}
    assert higher["fpr"] == {"value": 0.1111, "reason": None}
    assert lower["fpr"] == {"value": 0.1, "reason": None}
    assert fairness["gap"] == {"value": 0.0, "reason": None}
    assert fairness["fpr_gap"] == {"value": 0.0111, "reason": None}


def test_graded_rows_carry_label_outcome_and_manifest(standard, tmp_path):
    content, by_date = grade.grade(standard, TODAY)
    grade.write(tmp_path, content, by_date)
    rows = pd.read_parquet(tmp_path / "graded" / "2026-11-28.parquet")
    assert list(rows.columns) == data.FORECAST_COLUMNS + ["label", "outcome", "labels_manifest"]
    outcomes = dict(zip(rows["unit"], rows["outcome"]))
    assert [outcomes[u] for u in U[:6]] == ["tp", "tp", "fp", "fp", "fn", "fn"]
    assert outcomes["Harbor Islands"] == "tn"
    assert set(rows["labels_manifest"]) == {"2026-12-01"}
    assert json.loads((tmp_path / "grade.json").read_text())["windows"] == content["windows"]
    assert len(list((tmp_path / "graded").glob("*.parquet"))) == 28


def test_under_five_positives_is_insufficient_data(tmp_path):
    def one_surge(unit, day):
        return int(unit == U[0] and day == date(2026, 11, 28))

    content, _ = grade.grade(live_bucket(tmp_path, FIRST, LAST, label=one_surge, outcome=flagged).root, TODAY)
    for name in ("7d", "30d"):
        block = content["windows"][name]
        assert block["positives"] == 1
        for metric in ("f1", "precision", "recall"):
            assert block[metric] == {"value": None, "reason": "insufficient data"}
    fairness = content["fairness"]
    assert fairness["groups"]["higher"]["recall"] == {"value": None, "reason": "insufficient data"}
    assert fairness["groups"]["lower"]["fpr"]["value"] is not None  # plenty of negatives
    assert fairness["gap"] == {"value": None, "reason": "insufficient data"}
    assert fairness["fpr_gap"]["reason"] is None


def test_no_flagged_rows_make_precision_undefined(tmp_path):
    content, _ = grade.grade(live_bucket(tmp_path, FIRST, LAST, label=surges, outcome=lambda u, d: 0).root, TODAY)
    block = content["windows"]["7d"]
    assert block["precision"] == {"value": None, "reason": "undefined"}
    assert block["recall"] == {"value": 0.0, "reason": None}
    assert block["f1"] == {"value": 0.0, "reason": None}


def test_a_row_without_a_label_is_not_graded(tmp_path):
    def gap(unit, day):
        return None if (unit == U[0] and day == date(2026, 11, 28)) else surges(unit, day)

    content, by_date = grade.grade(live_bucket(tmp_path, FIRST, LAST, label=gap, outcome=flagged).root, TODAY)
    assert content["graded"]["rows_without_a_label"] == 1
    assert len(by_date[date(2026, 11, 28)]) == 23
    assert content["windows"]["7d"]["tp"] == 13


def test_nothing_due_yet_still_names_the_newest_version(tmp_path):
    # every forecast is newer than the end: nothing graded, both windows empty
    content, by_date = grade.grade(live_bucket(tmp_path, FIRST, LAST, label=surges).root, date(2026, 11, 2))
    assert by_date == {}
    assert content["windows"]["7d"]["positives"] == 0
    assert content["windows"]["7d"]["recall"]["reason"] == "insufficient data"
    assert content["fairness"]["groups"]["higher"]["negatives"] == 0
    assert content["model_version"] == "3"


def test_skipped_without_a_manifest_or_a_forecast(bucket, tmp_path):
    assert "no manifest" in grade.grade(bucket, TODAY)[0]["skipped"]
    root = live_bucket(tmp_path, FIRST, date(2026, 11, 3)).root
    for path in (root / "forecasts").glob("*.parquet"):
        path.unlink()
    assert grade.grade(root, TODAY) == ({"skipped": "no forecast file in the bucket yet"}, {})


def test_a_unit_with_no_poverty_group_fails():
    rows = pd.DataFrame({"unit": ["Atlantis"], "label": [1], "prediction": [1]})
    with pytest.raises(ContractError, match="Atlantis"):
        grade.group_counts(rows, data.poverty_groups())


def test_a_changed_labels_file_fails_the_md5_check(standard, tmp_path):
    import shutil

    copy = tmp_path / "copy"
    shutil.copytree(standard, copy)
    manifest = json.loads((copy / "manifests" / "latest.json").read_text())
    labels = copy / manifest["files"]["labels"]["content_path"].removeprefix("gs://boston-resilience-twin-data/")
    labels.write_bytes(labels.read_bytes() + b"x")
    assert grade.main(["--bucket", str(copy), "--today", "2026-12-03", "--out", str(tmp_path / "out")]) == 2


def test_each_forecast_carries_its_manifests_data_version(standard):
    content, _ = grade.grade(standard, TODAY)
    newest = data.read_forecast(standard / "forecasts" / "2026-11-28.parquet")
    assert content["data_version"] == newest["data_version"].iloc[0] == \
        data.data_version(standard / "manifests" / "2026-11-27.json")


def test_a_forecast_whose_data_version_is_not_its_manifests_fails(standard, tmp_path):
    import shutil

    copy = tmp_path / "copy"
    shutil.copytree(standard, copy)
    path = copy / "manifests" / "2026-11-20.json"
    path.write_bytes(path.read_bytes().replace(b'"as_of":"2026-11-20"', b'"as_of":"2026-11-20" '))
    with pytest.raises(ContractError, match="the forecast for 2026-11-21 carries data_version sha256:") as error:
        grade.grade(copy, TODAY)
    # it names the contract's fix and the date the forecast leaves the 30-day window
    assert "rerun that whole evening" in str(error.value)
    assert "from 2026-12-23 at the earliest" in str(error.value)


def test_a_replaced_manifest_older_than_the_window_still_grades(tmp_path):
    root = live_bucket(tmp_path, date(2026, 10, 25), LAST, label=surges, outcome=flagged).root
    # the evening of 2026-10-27 was rerun and its forecast (2026-10-28) not rewritten; the 30-day window is
    # 2026-10-30 to 2026-11-28, so no output reads that forecast and it is not checked
    path = root / "manifests" / "2026-10-27.json"
    path.write_bytes(path.read_bytes().replace(b'"as_of":"2026-10-27"', b'"as_of":"2026-10-27" '))
    content, by_date = grade.grade(root, TODAY)
    assert len(by_date[date(2026, 10, 28)]) == 24
    assert content["windows"]["30d"]["start"] == "2026-10-30"
    # the day it enters the window, the same file fails: end 2026-11-26, window from 2026-10-28
    with pytest.raises(ContractError, match="the forecast for 2026-10-28 carries data_version"):
        grade.grade(root, date(2026, 11, 28))


def test_an_evening_without_its_manifest_in_the_bucket_is_still_graded(tmp_path):
    root = live_bucket(tmp_path, FIRST, LAST, label=surges, outcome=flagged, skip_manifests=(date(2026, 11, 20),)).root
    content, by_date = grade.grade(root, TODAY)
    assert len(by_date[date(2026, 11, 21)]) == 24  # no manifests/2026-11-20.json to check it against
    assert content["graded"]["rows_without_a_label"] == 0


def test_the_command(standard, tmp_path, capsys, bucket):
    assert grade.main(["--bucket", str(standard), "--today", "2026-12-03", "--out", str(tmp_path)]) == 0
    assert capsys.readouterr().out.startswith("grade: 672 rows graded, labels final to 2026-11-28")
    assert grade.main(["--bucket", str(bucket), "--today", "2026-12-03", "--out", str(tmp_path / "e")]) == 0
    assert "graded nothing" in capsys.readouterr().out
    assert json.loads((tmp_path / "e" / "grade.json").read_text())["skipped"]
