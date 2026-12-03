"""The grade, drift and decide stubs (#163): they read D5's contract files, check them, and write nothing."""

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


def test_each_stub_reads_the_contract_files_and_writes_nothing(full_bucket):
    before = files(full_bucket)
    assert stubs.grade(full_bucket, TODAY) == (
        "grade stub (#169 replaces it): manifest 2026-11-25, labels final to 2026-11-22; will grade the 7- and "
        "30-day windows into monitoring/2026-12-03.json; writes nothing")
    assert stubs.drift(full_bucket, TODAY).startswith(
        "drift stub (#169 replaces it): forecast rows of 2026-11-25 (gs://boston-resilience-twin-data/dvc/files/md5/")
    assert stubs.decide(full_bucket, TODAY) == (
        "decide stub (#170 replaces it): monitoring output 2026-12-03, latest decision 2026-12-03; will write "
        "monitoring/decisions/2026-12-03.json and latest.json; writes nothing")
    assert files(full_bucket) == before


def test_the_stubs_on_an_empty_bucket(bucket):
    assert "no manifest yet" in stubs.grade(bucket, TODAY)
    assert "no manifest yet" in stubs.drift(bucket, TODAY)
    assert "no monitoring output for today, no decision file yet" in stubs.decide(bucket, TODAY)
    assert files(bucket) == []


@pytest.mark.parametrize("step", ["grade", "drift", "decide"])
def test_the_command_runs_each_step(bucket, capsys, step):
    assert stubs.main([step, "--bucket", str(bucket), "--today", "2026-12-03"]) == 0
    assert capsys.readouterr().out.startswith(f"{step} stub (#")


def test_a_broken_contract_file_fails_the_step(bucket, capsys):
    (bucket / "manifests" / "latest.json").write_text(json.dumps({"contract": "manifest/v1"}), encoding="utf-8")
    assert stubs.main(["grade", "--bucket", str(bucket), "--today", "2026-12-03"]) == 2
    assert "data-manifest.schema.json" in capsys.readouterr().err


def test_a_bad_date_fails_the_step(bucket, capsys):
    assert stubs.main(["decide", "--bucket", str(bucket), "--today", "tomorrow"]) == 2
    assert "decide stub failed" in capsys.readouterr().err
