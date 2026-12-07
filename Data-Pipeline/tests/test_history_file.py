"""The history file (#239, history/v1): built from the labels, checked against its contract, and published
without ever moving the history back."""

import json
import logging
from datetime import date

import pandas as pd
import pytest
from bucket_fakes import fake_bucket
from google.api_core import exceptions

import history_file as hf
import live_manifest as lm
from data_bucket import REPO_ROOT, NoBucketAccess

FIXTURE = REPO_ROOT / "docs" / "contracts" / "fixtures" / "forecasts" / "history.json"
UNITS = json.loads(hf.SCHEMA.read_text(encoding="utf-8"))["$defs"]["unit"]["enum"]
AS_OF = date(2026, 11, 25)
LAST = date(2026, 11, 22)
# The fixture's surge days, by day: ten across seven neighborhoods.
IN_SURGE = {
    "2026-11-17": ["Allston"],
    "2026-11-18": ["Back Bay", "Brighton", "Dorchester", "Jamaica Plain", "Roxbury", "West Roxbury"],
    "2026-11-19": ["Brighton", "Dorchester", "West Roxbury"],
}


def fixture():
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def labels_for(days, in_surge, warm_up=()):
    """Labels for every neighborhood on each [date, requests, usual, _] day. Allston holds the snow and ice
    requests and their mean, Back Bay the tree requests and theirs; every other neighborhood has none. A
    warm-up day has no labels yet, as before the rule's first full baseline."""
    rows = []
    for day, requests, usual, _ in days:
        for unit in UNITS:
            rows.append({
                "unit": unit,
                "date": pd.Timestamp(day),
                "surge": pd.NA if day in warm_up else unit in in_surge.get(day, []),
                "rule_id": "sd_k2_m5",
                "requests_snow_ice": requests // 2 if unit == "Allston" else 0,
                "requests_tree": requests - requests // 2 if unit == "Back Bay" else 0,
                "mean_snow_ice": usual / 2 if unit == "Allston" else 0.0,
                "mean_tree": usual / 2 if unit == "Back Bay" else 0.0,
            })
    frame = pd.DataFrame(rows)
    frame["surge"] = frame["surge"].astype("boolean")
    return frame


def fixture_labels():
    """Labels that give the contract's fixture, with a warm-up day before it (2026-11-15) and a day after the
    last final one (2026-11-23), which the file leaves out."""
    days = [["2026-11-15", 50, 30.0, 0], *fixture()["days"], ["2026-11-23", 400, 30.0, 0]]
    return labels_for(days, IN_SURGE, warm_up={"2026-11-15"})


# ---- build ----

def test_build_gives_the_contract_fixture():
    expected = fixture()
    built = hf.build(fixture_labels(), as_of=AS_OF, last=LAST, data_version=expected["data_version"])
    assert built == expected
    hf.validate(built)


def test_build_adds_both_storm_groups_over_the_neighborhoods():
    built = hf.build(fixture_labels(), as_of=AS_OF, last=LAST, data_version=fixture()["data_version"])
    day = built["days"][2]
    assert day == ["2026-11-18", 212, 29.1, 6]  # 106 snow and ice in Allston plus 106 trees in Back Bay
    by_unit = {entry["unit"]: entry["by_year"] for entry in built["surge_days"]}
    assert by_unit["Brighton"] == [2] and by_unit["Allston"] == [1] and by_unit["Mattapan"] == [0]


def test_build_starts_at_the_first_fully_labeled_day_and_stops_at_the_last_final_one():
    built = hf.build(fixture_labels(), as_of=AS_OF, last=date(2026, 11, 20), data_version=fixture()["data_version"])
    assert (built["first"], built["last"]) == ("2026-11-16", "2026-11-20")
    assert [day[0] for day in built["days"]] == ["2026-11-16", "2026-11-17", "2026-11-18", "2026-11-19",
                                                "2026-11-20"]


def test_build_counts_each_year_apart():
    days = [["2026-12-30", 40, 20.0, 0], ["2026-12-31", 90, 20.0, 0], ["2027-01-01", 120, 21.0, 0],
            ["2027-01-02", 30, 21.0, 0]]
    in_surge = {"2026-12-31": ["Dorchester", "Hyde Park"], "2027-01-01": ["Dorchester", "Roxbury", "South End"]}
    built = hf.build(labels_for(days, in_surge), as_of=date(2027, 1, 5), last=date(2027, 1, 2),
                     data_version=fixture()["data_version"])
    assert built["years"] == [2026, 2027]
    by_unit = {entry["unit"]: entry["by_year"] for entry in built["surge_days"]}
    assert by_unit["Dorchester"] == [1, 1] and by_unit["Hyde Park"] == [1, 0] and by_unit["South End"] == [0, 1]
    assert [day[3] for day in built["days"]] == [0, 2, 3, 0]
    hf.validate(built)


def test_build_refuses_a_day_without_every_neighborhood():
    labels = fixture_labels()
    labels = labels.drop(labels[(labels["unit"] == "Fenway") & (labels["date"] == "2026-11-19")].index)
    with pytest.raises(hf.HistoryError, match="1 days from 2026-11-16 to 2026-11-22 do not have all 24"):
        hf.build(labels, as_of=AS_OF, last=LAST, data_version=fixture()["data_version"])


def test_build_refuses_a_missing_label_after_the_first_day():
    labels = fixture_labels()
    labels.loc[(labels["unit"] == "Roxbury") & (labels["date"] == "2026-11-20"), "surge"] = pd.NA
    with pytest.raises(hf.HistoryError, match="1 neighborhood-days after 2026-11-16 have no label.*Roxbury"):
        hf.build(labels, as_of=AS_OF, last=LAST, data_version=fixture()["data_version"])


def test_build_refuses_two_surge_rules_and_a_last_day_before_the_labels():
    labels = fixture_labels()
    labels.loc[labels["date"] == "2026-11-20", "rule_id"] = "sd_k1.5_m3"
    with pytest.raises(hf.HistoryError, match="2 surge rules"):
        hf.build(labels, as_of=AS_OF, last=LAST, data_version=fixture()["data_version"])
    with pytest.raises(hf.HistoryError, match="before the first labeled day"):
        hf.build(fixture_labels(), as_of=AS_OF, last=date(2026, 11, 10), data_version=fixture()["data_version"])
    unlabeled = fixture_labels().assign(surge=pd.NA)
    unlabeled["surge"] = unlabeled["surge"].astype("boolean")
    with pytest.raises(hf.HistoryError, match="no day has a label"):
        hf.build(unlabeled, as_of=AS_OF, last=LAST, data_version=fixture()["data_version"])


def test_validate_refuses_a_file_that_breaks_the_contract():
    broken = fixture()
    broken["surge_days"].pop()
    broken["days"][0][3] = 25
    with pytest.raises(hf.HistoryError, match="breaks its contract.*days/0/3.*surge_days"):
        hf.validate(broken)


def test_dump_is_compact_json():
    data = hf.dump(fixture())
    assert b", " not in data and b": " not in data
    assert json.loads(data) == fixture()


# ---- publish ----

def stored(bucket):
    return json.loads(bucket.fake.objects[hf.PATH][0])


def test_publish_writes_the_first_file_and_replaces_an_older_one():
    bucket = fake_bucket()
    assert hf.publish(bucket, hf.dump(fixture()), AS_OF) is True
    assert bucket.fake.objects[hf.PATH][1] == "application/json"
    newer = {**fixture(), "as_of": "2026-11-26"}
    assert hf.publish(bucket, hf.dump(newer), date(2026, 11, 26)) is True
    assert stored(bucket)["as_of"] == "2026-11-26"


def test_publish_never_moves_the_history_back(caplog):
    bucket = fake_bucket()
    hf.publish(bucket, hf.dump({**fixture(), "as_of": "2026-11-26"}), date(2026, 11, 26))
    with caplog.at_level(logging.INFO, logger="history_file"):
        assert hf.publish(bucket, hf.dump(fixture()), AS_OF) is False
    assert stored(bucket)["as_of"] == "2026-11-26"
    assert "newer than 2026-11-25; left as it is" in caplog.text


def test_publish_replaces_an_unreadable_file(caplog):
    bucket = fake_bucket()
    bucket.fake.objects[hf.PATH] = (b"not json", "application/json")
    with caplog.at_level(logging.WARNING, logger="history_file"):
        assert hf.publish(bucket, hf.dump(fixture()), AS_OF) is True
    assert stored(bucket) == fixture()
    assert "is not a readable history file; replacing it" in caplog.text


def test_publish_fails_when_the_bucket_refuses():
    bucket = fake_bucket(refuse=exceptions.Forbidden("no access"))
    with pytest.raises(NoBucketAccess, match="reading gs://boston-resilience-twin-data/forecasts/history.json"):
        hf.publish(bucket, hf.dump(fixture()), AS_OF)


# ---- write_history ----

def evening(tmp_path):
    """A repo with the evening's labels and the manifest write_manifest left for them; returns its data_version."""
    labels = tmp_path / lm.LABELS
    labels.parent.mkdir(parents=True)
    fixture_labels().to_parquet(labels, index=False)
    manifest = {"as_of": AS_OF.isoformat(), "contract": "manifest/v1", "last_final_label_date": LAST.isoformat(),
                "files": {"labels": {"md5": lm.file_md5(labels)}}}
    data = json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode("utf-8")
    folder = lm.forecast_dir(AS_OF, tmp_path)
    folder.mkdir(parents=True)
    (folder / "manifest.json").write_bytes(data)
    return lm.data_version(data)


def test_write_history_publishes_the_labels_the_manifest_names(tmp_path):
    version = evening(tmp_path)
    bucket = fake_bucket()
    result = hf.write_history(AS_OF, version, repo=tmp_path, bucket=bucket)
    assert result == {"uri": "gs://boston-resilience-twin-data/forecasts/history.json", "first": "2026-11-16",
                      "last": "2026-11-22", "label_rows": 9 * 24, "days": 7, "written": True}
    assert stored(bucket) == {**fixture(), "data_version": version}


def test_write_history_refuses_another_manifest_or_other_labels(tmp_path):
    version = evening(tmp_path)
    with pytest.raises(hf.HistoryError, match="is not the manifest write_manifest returned"):
        hf.write_history(AS_OF, "sha256:" + "0" * 64, repo=tmp_path, bucket=fake_bucket())
    (tmp_path / lm.LABELS).write_bytes(b"other labels")
    with pytest.raises(hf.HistoryError, match="is not the labels file the manifest names"):
        hf.write_history(AS_OF, version, repo=tmp_path, bucket=fake_bucket())
    with pytest.raises(hf.HistoryError, match="no manifest at .*write_manifest writes it first"):
        hf.write_history(date(2026, 11, 26), version, repo=tmp_path, bucket=fake_bucket())


# ---- by hand ----

def bucket_for(monkeypatch):
    bucket = fake_bucket()
    monkeypatch.setattr(hf.DataBucket, "from_repo", classmethod(lambda cls, repo=None, client=None: bucket))
    return bucket


def test_by_hand_it_writes_the_newest_evening_on_disk(tmp_path, monkeypatch, capsys):
    version = evening(tmp_path)
    lm.forecast_dir(date(2026, 11, 26), tmp_path).mkdir()  # a later evening's rows, with no manifest yet
    bucket = bucket_for(monkeypatch)
    hf.main(["--repo", str(tmp_path)])
    assert stored(bucket) == {**fixture(), "data_version": version}
    assert json.loads(capsys.readouterr().out)["written"] is True


def test_by_hand_it_keeps_a_newer_file_and_names_what_it_cannot_find(tmp_path, monkeypatch, capsys):
    evening(tmp_path)
    bucket = bucket_for(monkeypatch)
    hf.publish(bucket, hf.dump({**fixture(), "as_of": "2026-11-26"}), date(2026, 11, 26))
    hf.main(["--repo", str(tmp_path), "--as-of", "2026-11-25"])
    assert json.loads(capsys.readouterr().out)["written"] is False
    assert stored(bucket)["as_of"] == "2026-11-26"
    with pytest.raises(SystemExit, match="history_file: no manifest at .*2026-11-27"):
        hf.main(["--repo", str(tmp_path), "--as-of", "2026-11-27"])
    with pytest.raises(SystemExit, match="history_file: no evening manifest under"):
        hf.main(["--repo", str(tmp_path / "empty")])
