"""monitoring.metrics (#169): the projects.timeSeries.create body, from metric-names.json, with nulls left
out and forecast_freshness_hours on every run that has a forecast."""

from __future__ import annotations

import copy
import json
from datetime import date, datetime, timezone

import pytest
from builders import live_bucket
from conftest import FIXTURES, put_fixture

from monitoring import metrics
from monitoring.contracts import ContractError

NOW = datetime(2026, 12, 3, 13, 0, tzinfo=timezone.utc)
OUTPUT = json.loads((FIXTURES / "monitoring" / "2026-12-03.json").read_text(encoding="utf-8"))
DECISION = json.loads((FIXTURES / "monitoring" / "decisions" / "2026-12-03.json").read_text(encoding="utf-8"))


def test_every_metric_of_a_full_run():
    points = metrics.values(OUTPUT, 14.0, DECISION)
    names = [(name, labels) for name, labels, _ in points]
    assert names == [
        ("positives", {"window": "7d"}), ("f1", {"window": "7d"}), ("precision", {"window": "7d"}),
        ("recall", {"window": "7d"}), ("positives", {"window": "30d"}), ("f1", {"window": "30d"}),
        ("precision", {"window": "30d"}), ("recall", {"window": "30d"}), ("fairness_gap", {}),
        ("group_fpr", {"group": "higher"}), ("group_fpr", {"group": "lower"}), ("fpr_gap", {}),
        ("drift_share", {}), ("forecast_freshness_hours", {}), ("retrain_decision", {"source": DECISION["source"]})]
    assert points[-1][2] == (1 if DECISION["retrain"] else 0)


def test_a_null_metric_writes_no_point():
    output = copy.deepcopy(OUTPUT)
    output["windows"]["7d"]["f1"] = {"value": None, "reason": "insufficient data"}
    output["drift"]["share"] = {"value": None, "reason": "no data"}
    names = [(name, labels) for name, labels, _ in metrics.values(output, None, None)]
    assert ("f1", {"window": "7d"}) not in names and ("drift_share", {}) not in names
    assert ("positives", {"window": "7d"}) in names
    assert metrics.values(None, 3.5, None) == [("forecast_freshness_hours", {}, 3.5)]


def test_the_body_follows_metric_names():
    series = metrics.time_series([("f1", {"window": "7d"}, 0.4762), ("positives", {"window": "30d"}, 20)], NOW)
    assert series[0] == {
        "metric": {"type": "custom.googleapis.com/brt/f1", "labels": {"window": "7d"}},
        "resource": {"type": "global", "labels": {"project_id": "boston-resilience-twin"}},
        "metricKind": "GAUGE", "valueType": "DOUBLE",
        "points": [{"interval": {"endTime": "2026-12-03T13:00:00Z"}, "value": {"doubleValue": 0.4762}}]}
    assert series[1]["valueType"] == "INT64"
    assert series[1]["points"][0]["value"] == {"int64Value": "20"}


@pytest.mark.parametrize(("point", "message"), [
    (("accuracy", {}, 1.0), "not a metric"),
    (("f1", {}, 0.5), "takes the labels"),
    (("f1", {"window": "14d"}, 0.5), "is not one of"),
    (("retrain_decision", {"source": "cron"}, 1), "is not one of"),
])
def test_a_point_outside_the_contract_is_refused(point, message):
    with pytest.raises(ContractError, match=message):
        metrics.time_series([point], NOW)


def test_freshness_from_the_newest_forecast(bucket, tmp_path):
    assert metrics.freshness_hours(bucket, NOW) is None
    root = live_bucket(tmp_path, date(2026, 11, 30), date(2026, 12, 2)).root
    # the builder issues each forecast at 23:00 UTC the day before its date: 2026-12-01T23:00Z
    assert metrics.freshness_hours(root, NOW) == 38.0


def test_the_command(tmp_path, capsys):
    root = live_bucket(tmp_path / "bucket", date(2026, 11, 30), date(2026, 12, 2)).root
    put_fixture(root, "monitoring/decisions/2026-12-03.json", "monitoring/decisions/2026-12-03.json")
    work = tmp_path / "work"
    put_fixture(work, "monitoring/2026-12-03.json", "monitoring/2026-12-03.json")
    out = tmp_path / "timeseries.json"
    args = ["--bucket", str(root), "--today", "2026-12-03", "--now", "2026-12-03T13:00:00Z", "--work", str(work),
            "--out", str(out)]
    assert metrics.main(args) == 0
    assert len(json.loads(out.read_text())["timeSeries"]) == 15
    assert capsys.readouterr().out.startswith("metrics: 15 points: positives{'window': '7d'}")


def test_the_command_after_a_failed_step_builds_freshness_only(tmp_path, capsys):
    root = live_bucket(tmp_path / "bucket", date(2026, 11, 30), date(2026, 12, 2)).root
    put_fixture(root, "monitoring/decisions/2026-12-03.json", "monitoring/decisions/2026-12-03.json")
    work = tmp_path / "work"
    put_fixture(work, "monitoring/2026-12-03.json", "monitoring/2026-12-03.json")  # ignored: the run failed
    out = tmp_path / "timeseries.json"
    args = ["--bucket", str(root), "--today", "2026-12-03", "--now", "2026-12-03T13:00:00Z", "--work", str(work),
            "--out", str(out), "--freshness-only"]
    assert metrics.main(args) == 0
    (series,) = json.loads(out.read_text())["timeSeries"]
    assert series["metric"]["type"] == "custom.googleapis.com/brt/forecast_freshness_hours"
    assert series["points"][0]["value"] == {"doubleValue": 38.0}
    assert "freshness only: a step before this one failed" in capsys.readouterr().out


def test_the_command_before_the_first_forecast(bucket, tmp_path, capsys):
    out = tmp_path / "timeseries.json"
    args = ["--bucket", str(bucket), "--today", "2026-12-03", "--now", "2026-12-03T13:00:00Z", "--work",
            str(tmp_path), "--out", str(out)]
    assert metrics.main(args) == 0
    assert json.loads(out.read_text()) == {"timeSeries": []}
    assert "nothing to write yet" in capsys.readouterr().out
    assert metrics.main([*args[:4], "--now", "13:00", *args[6:]]) == 2
    assert "metrics failed" in capsys.readouterr().err
