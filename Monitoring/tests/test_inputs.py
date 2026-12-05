"""monitoring.inputs (#169): the DVC files and the model version the runner fetches."""

from __future__ import annotations

import json
from datetime import date

from builders import RUN_ID, live_bucket

from monitoring import inputs

FIRST, LAST = date(2026, 11, 1), date(2026, 12, 2)


def test_the_plan_lists_labels_features_and_fourteen_evenings_of_rows(tmp_path):
    root = live_bucket(tmp_path, FIRST, LAST).root
    plan = inputs.plan(root)
    latest = json.loads((root / "manifests" / "latest.json").read_text())
    uris = [f["uri"] for f in plan["files"]]
    assert uris[:2] == [latest["files"]["labels"]["content_path"], latest["files"]["features"]["content_path"]]
    assert len(uris) == 2 + 14 == len(set(uris))
    for entry in plan["files"]:
        assert entry["path"] == entry["uri"].removeprefix("gs://boston-resilience-twin-data/")
        assert (root / entry["path"]).is_file()
    assert (plan["model_version"], plan["model_run_id"], plan["why"]) == ("3", RUN_ID, "newest forecast 2026-12-02")


def test_an_evening_without_a_manifest_is_left_out(tmp_path):
    root = live_bucket(tmp_path, FIRST, LAST, skip_manifests=(date(2026, 11, 30),)).root
    assert len(inputs.plan(root)["files"]) == 2 + 13


def test_nothing_to_fetch_before_the_first_forecast(bucket, tmp_path):
    assert inputs.plan(bucket) == {"files": [], "model_version": None, "model_run_id": None,
                                   "why": "no manifest in the bucket yet"}
    root = live_bucket(tmp_path, FIRST, date(2026, 11, 2)).root
    for path in (root / "forecasts").glob("*.parquet"):
        path.unlink()
    assert inputs.plan(root)["why"] == "no forecast file in the bucket yet"


def test_the_command(tmp_path, bucket, capsys):
    out = tmp_path / "inputs.json"
    assert inputs.main(["--bucket", str(bucket), "--out", str(out)]) == 0
    assert json.loads(out.read_text())["files"] == []
    assert "inputs: 0 files, model version None" in capsys.readouterr().out
    (bucket / "manifests" / "latest.json").write_text("{}")
    assert inputs.main(["--bucket", str(bucket), "--out", str(out)]) == 2
    assert "inputs failed" in capsys.readouterr().err
