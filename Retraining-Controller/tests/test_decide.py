import json
from datetime import date

import pytest

from conftest import put_fixture
from monitoring.contracts import read
from retraining import decide, thresholds

TODAY = date(2026, 12, 3)


@pytest.fixture
def model_dir(tmp_path):
    folder = tmp_path / "model"
    folder.mkdir()
    (folder / "metadata.json").write_text(json.dumps({"validation": {"f1": 0.3435}}), encoding="utf-8")
    return folder


def test_a_day_with_an_output_writes_the_dated_decision_and_an_identical_latest(bucket, model_dir, tmp_path,
                                                                                  thresholds_file):
    put_fixture(bucket, "monitoring/2026-12-03.json", "monitoring/2026-12-03.json")
    out = tmp_path / "out"
    said = decide.decide(bucket, TODAY, model_dir, out, thresholds.load())
    dated, latest = out / "monitoring/decisions/2026-12-03.json", out / "monitoring/decisions/latest.json"
    assert dated.read_bytes() == latest.read_bytes()
    decision = read(dated, "decision")
    assert decision["reasons"] == ["fairness_gap"] and decision["cooldown_until"] == "2026-12-17"
    assert "retrain: fairness_gap" in said and "F1 floor 0.2435" in said


def test_no_output_for_today_writes_nothing(bucket, model_dir, tmp_path, thresholds_file):
    put_fixture(bucket, "monitoring/2026-11-27.json", "monitoring/2026-11-27.json")
    said = decide.decide(bucket, TODAY, model_dir, tmp_path / "out", thresholds.load())
    assert "no decision written" in said
    assert not (tmp_path / "out").exists()


def test_without_a_model_folder_the_f1_test_is_skipped(bucket, tmp_path, thresholds_file):
    put_fixture(bucket, "monitoring/2026-11-27.json", "monitoring/2026-11-27.json")
    said = decide.decide(bucket, date(2026, 11, 27), None, tmp_path / "out", thresholds.load())
    assert "no retrain" in said and "no F1 test" in said
    assert read(tmp_path / "out/monitoring/decisions/latest.json", "decision")["retrain"] is False


@pytest.mark.parametrize("metadata", [{}, {"validation": {"f1": 1.5}}, {"validation": {"f1": True}}])
def test_metadata_without_a_usable_validation_f1_fails(tmp_path, metadata):
    (tmp_path / "metadata.json").write_text(json.dumps(metadata), encoding="utf-8")
    with pytest.raises(decide.ContractError):
        decide.validation_f1(tmp_path)


def test_main_writes_and_exits_0(bucket, model_dir, tmp_path, thresholds_file, capsys):
    put_fixture(bucket, "monitoring/2026-12-03.json", "monitoring/2026-12-03.json")
    code = decide.main(["--bucket", str(bucket), "--today", "2026-12-03", "--model", str(model_dir),
                        "--out", str(tmp_path / "out")])
    assert code == 0 and "decision 2026-12-03" in capsys.readouterr().out


def test_main_exits_2_on_a_broken_output(bucket, tmp_path, thresholds_file, capsys):
    (bucket / "monitoring/2026-12-03.json").write_text("{}", encoding="utf-8")
    code = decide.main(["--bucket", str(bucket), "--today", "2026-12-03", "--out", str(tmp_path / "out")])
    assert code == 2 and "decide failed" in capsys.readouterr().err


def test_main_exits_2_on_a_broken_thresholds_file(bucket, tmp_path, thresholds_file, capsys):
    thresholds_file.write_text("drift: 1\n", encoding="utf-8")
    code = decide.main(["--bucket", str(bucket), "--today", "2026-12-03", "--out", str(tmp_path / "out")])
    assert code == 2


def test_main_exits_2_without_a_thresholds_file(bucket, tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("RETRAINING_THRESHOLDS", str(tmp_path / "missing.yaml"))
    code = decide.main(["--bucket", str(bucket), "--today", "2026-12-03", "--out", str(tmp_path / "out")])
    assert code == 2 and "decide failed" in capsys.readouterr().err
