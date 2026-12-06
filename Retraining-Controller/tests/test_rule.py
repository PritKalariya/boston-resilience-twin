import copy
import hashlib
import json
from datetime import date, timedelta

import pytest

from conftest import FIXTURES
from retraining import rule, thresholds

TODAY = date(2026, 12, 3)


@pytest.fixture
def t(thresholds_file):
    return thresholds.load()


@pytest.fixture
def output():
    return json.loads((FIXTURES / "monitoring" / "2026-12-03.json").read_text(encoding="utf-8"))


def with_share(output, share):
    out = copy.deepcopy(output)
    out["drift"]["share"] = {"value": share, "reason": None} if share is not None else {"value": None, "reason": "no data"}
    return out


def test_the_thresholds_are_read_and_hashed_from_the_same_bytes(thresholds_file, t):
    assert t.f1_margin == 0.10 and t.f1_min_positives == 20 and t.drift_days == 3 and t.cooldown_days == 14
    assert t.sha256 == hashlib.sha256(thresholds_file.read_bytes()).hexdigest()
    assert t.f1_floor(0.3435) == 0.2435


def test_the_committed_thresholds_file_loads(monkeypatch):
    monkeypatch.delenv("RETRAINING_THRESHOLDS", raising=False)
    t = thresholds.load()
    assert len(t.sha256) == 64 and t.fairness_gap == 0.15 and t.alert_drift_share >= t.drift_share


@pytest.mark.parametrize("change, message", [
    (("drift", "days", 0), "days is 0"),
    (("f1_decay", "min_positives", 3), "min_positives is 3"),
    (("f1_decay", "margin", "x"), "margin must be a number"),
    (("fairness", "min_group_positives", 5.5), "must be an integer"),
    (("drift", "share", True), "share must be a number"),
    (("alerts", "drift_share", 2), "drift_share is 2"),
])
def test_a_threshold_out_of_range_is_refused(tmp_path, change, message):
    import yaml

    content = {"f1_decay": {"margin": 0.1, "min_positives": 20}, "drift": {"share": 0.2, "days": 3},
               "fairness": {"gap": 0.15, "min_group_positives": 5}, "cooldown_days": 14,
               "alerts": {"drift_share": 0.35}}
    section, key, value = change
    content[section][key] = value
    path = tmp_path / "bad.yaml"
    path.write_text(yaml.safe_dump(content))
    with pytest.raises(thresholds.ThresholdsError, match=message):
        thresholds.load(path)


def test_a_file_without_a_section_is_refused(tmp_path):
    path = tmp_path / "bad.yaml"
    path.write_text("f1_decay: {margin: 0.1}\n")
    with pytest.raises(thresholds.ThresholdsError, match="not a thresholds file"):
        thresholds.load(path)


def test_the_fixture_day_fires_on_the_recall_gap_only(t, output):
    # gap 0.2418 with 13 and 7 positives; F1 0.4308 is above any floor below it; drift 0.129 under 0.20
    assert rule.reasons(TODAY, {TODAY: output}, 0.3435, t) == ["fairness_gap"]


def test_f1_decay_needs_the_minimum_positives(t, output):
    low = copy.deepcopy(output)
    low["windows"]["30d"]["f1"]["value"] = 0.1
    assert rule.f1_decay(low, 0.3435, t)
    low["windows"]["30d"]["positives"] = 19
    assert not rule.f1_decay(low, 0.3435, t)


def test_f1_decay_is_skipped_without_a_validation_f1_or_with_a_null_f1(t, output):
    low = copy.deepcopy(output)
    low["windows"]["30d"]["f1"] = {"value": None, "reason": "insufficient data"}
    assert not rule.f1_decay(low, 0.3435, t)
    assert not rule.f1_decay(output, None, t)


def test_the_floor_is_strict(t, output):
    at = copy.deepcopy(output)
    at["windows"]["30d"]["f1"]["value"] = 0.2435
    assert not rule.f1_decay(at, 0.3435, t)


def test_drift_must_last_every_one_of_the_days(t, output):
    outputs = {TODAY - timedelta(days=n): with_share(output, 0.25) for n in range(3)}
    assert rule.drift_persistent(TODAY, outputs, t)
    outputs[TODAY - timedelta(days=1)] = with_share(output, 0.19)
    assert not rule.drift_persistent(TODAY, outputs, t)


def test_a_missing_day_or_a_null_share_breaks_the_drift_run(t, output):
    outputs = {TODAY: with_share(output, 0.3), TODAY - timedelta(days=2): with_share(output, 0.3)}
    assert not rule.drift_persistent(TODAY, outputs, t)
    outputs[TODAY - timedelta(days=1)] = with_share(output, None)
    assert not rule.drift_persistent(TODAY, outputs, t)


def test_the_gap_needs_both_groups_to_have_the_minimum(t, output):
    few = copy.deepcopy(output)
    few["fairness"]["groups"]["lower"]["positives"] = 4
    assert not rule.fairness_gap(few, t)
    few["fairness"]["gap"] = {"value": None, "reason": "insufficient data"}
    assert not rule.fairness_gap(few, t)


def test_the_sparse_fixture_gives_no_reason(t):
    sparse = json.loads((FIXTURES / "monitoring" / "2026-11-27.json").read_text(encoding="utf-8"))
    day = date(2026, 11, 27)
    assert rule.reasons(day, {day: sparse}, 0.3435, t) == []


def test_a_decision_with_reasons_opens_the_cooldown(t):
    yes = rule.decision(TODAY, ["fairness_gap"], t)
    assert yes["retrain"] and yes["cooldown_until"] == "2026-12-17" and yes["source"] == "live"
    assert yes["thresholds_sha256"] == t.sha256 and yes["forced"] is False
    no = rule.decision(TODAY, [], t, source="replay")
    assert not no["retrain"] and no["cooldown_until"] is None and no["source"] == "replay"
