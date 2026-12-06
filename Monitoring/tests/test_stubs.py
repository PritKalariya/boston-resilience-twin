"""The decide stub (#163): it reads D5's contract files, checks them, and writes nothing. #169 replaced the
grade and drift stubs (test_grade.py, test_drift.py)."""

from __future__ import annotations

import json
from datetime import date

import pytest
from conftest import put_fixture

from monitoring import stubs

TODAY = date(2026, 12, 3)


def files(root):
    return sorted(p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file())


@pytest.fixture
def full_bucket(bucket):
    put_fixture(bucket, "manifests/latest.json", "manifests/latest.json")
    put_fixture(bucket, "monitoring/2026-12-03.json", "monitoring/2026-12-03.json")
    put_fixture(bucket, "monitoring/decisions/latest.json", "monitoring/decisions/latest.json")
    return bucket


def test_the_stub_reads_the_contract_files_and_writes_nothing(full_bucket):
    before = files(full_bucket)
    assert stubs.decide(full_bucket, TODAY) == (
        "decide stub (#170 replaces it): monitoring output 2026-12-03, latest decision 2026-12-03; will write "
        "monitoring/decisions/2026-12-03.json and latest.json; writes nothing")
    assert files(full_bucket) == before


def test_the_stub_on_an_empty_bucket(bucket):
    assert "no monitoring output for today, no decision file yet" in stubs.decide(bucket, TODAY)
    assert files(bucket) == []


def test_only_decide_is_left():
    assert sorted(stubs.STEPS) == ["decide"]


def test_the_command_runs_the_step(bucket, capsys):
    assert stubs.main(["decide", "--bucket", str(bucket), "--today", "2026-12-03"]) == 0
    assert capsys.readouterr().out.startswith("decide stub (#170")


def test_a_broken_contract_file_fails_the_step(bucket, capsys):
    (bucket / "monitoring" / "decisions" / "latest.json").write_text(json.dumps({"contract": "x"}), encoding="utf-8")
    assert stubs.main(["decide", "--bucket", str(bucket), "--today", "2026-12-03"]) == 2
    assert "retrain-decision.schema.json" in capsys.readouterr().err


def test_a_bad_date_fails_the_step(bucket, capsys):
    assert stubs.main(["decide", "--bucket", str(bucket), "--today", "tomorrow"]) == 2
    assert "decide stub failed" in capsys.readouterr().err
