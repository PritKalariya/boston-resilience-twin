"""monitoring.output (#169): monitoring/<date>.json from grade.json and drift.json, checked against the
schema and the contract's cross-field rules."""

from __future__ import annotations

import copy
import json
from datetime import date

import pytest
from conftest import FIXTURES

from monitoring import output
from monitoring.contracts import ContractError

TODAY = date(2026, 12, 3)
FIXTURE = json.loads((FIXTURES / "monitoring" / "2026-12-03.json").read_text(encoding="utf-8"))


def parts():
    grade = {key: copy.deepcopy(FIXTURE[key]) for key in ("model_version", "data_version", "windows", "fairness")}
    grade["graded"] = {"rows": 1}  # extra counts stay out of the contract file
    drift = {**copy.deepcopy(FIXTURE["drift"]), "untested_features": [], "current": {}}
    return grade, drift


def test_the_fixture_round_trips():
    assert output.build(TODAY, *parts()) == FIXTURE


def test_a_schema_break_is_refused():
    grade, drift = parts()
    grade["windows"]["7d"]["f1"] = {"value": None, "reason": "because"}
    with pytest.raises(ContractError, match="breaks its schema at windows/7d/f1"):
        output.build(TODAY, grade, drift)
    grade, drift = parts()
    drift["drifted_features"] = ["wx_tmax_c", "wx_tmax_c"]
    with pytest.raises(ContractError, match="drift/drifted_features"):
        output.build(TODAY, grade, drift)


def broken(change):
    grade, drift = parts()
    change(grade, drift)
    return grade, drift


@pytest.mark.parametrize(("change", "message"), [
    (lambda g, d: g["windows"]["7d"].update(end="2026-11-30"), "share their end"),
    (lambda g, d: [g["windows"][w].update(end="2026-12-02") for w in g["windows"]], "date - 2 days"),
    (lambda g, d: g["windows"]["7d"].update(positives=8), "positives is not tp \\+ fn"),
    (lambda g, d: g["windows"]["30d"].update(positives=6, tp=4, fn=2), "fewer positives"),
    (lambda g, d: g["fairness"]["groups"]["higher"].update(positives=30), "groups' positives"),
    (lambda g, d: g["fairness"]["groups"]["higher"].update(fp=40), "groups' false positives"),
    (lambda g, d: g["fairness"]["groups"]["higher"].update(fp=20, negatives=3), "more false positives than negatives"),
])
def test_the_cross_field_rules(change, message):
    with pytest.raises(ContractError, match=message):
        output.build(TODAY, *broken(change))


def test_the_command_writes_the_file(tmp_path, capsys):
    grade, drift = parts()
    (tmp_path / "grade.json").write_text(json.dumps(grade))
    (tmp_path / "drift.json").write_text(json.dumps(drift))
    assert output.main(["--today", "2026-12-03", "--work", str(tmp_path)]) == 0
    assert json.loads((tmp_path / "monitoring" / "2026-12-03.json").read_text()) == FIXTURE
    assert "windows end 2026-12-01" in capsys.readouterr().out


def test_the_command_writes_nothing_after_a_skip(tmp_path, capsys):
    (tmp_path / "grade.json").write_text(json.dumps({"skipped": "no manifest in the bucket yet"}))
    (tmp_path / "drift.json").write_text(json.dumps({"skipped": "no manifest in the bucket yet"}))
    assert output.main(["--today", "2026-12-03", "--work", str(tmp_path)]) == 0
    assert "none written (no manifest in the bucket yet)" in capsys.readouterr().out
    assert not (tmp_path / "monitoring").exists()


def test_the_command_fails_without_its_inputs(tmp_path, capsys):
    assert output.main(["--today", "2026-12-03", "--work", str(tmp_path)]) == 2
    assert "monitoring output failed" in capsys.readouterr().err
