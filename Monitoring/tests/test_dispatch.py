"""The dispatch rule (#163): when the monitor workflow dispatches a retrain of model.yml, and when not.

The three cases #163 names come first: no retrain, no dispatch; retrain, one dispatch; forced, one dispatch.
The decisions are D5's fixtures (docs/contracts/fixtures/monitoring/decisions/), changed only where a case
needs it, so every file the rule reads matches the contract's schema.
"""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import pytest
from conftest import FIXTURES, put_fixture

from monitoring import contracts, dispatch

QUIET = "monitoring/decisions/2026-11-27.json"  # retrain false, no reasons
RETRAIN = "monitoring/decisions/2026-12-03.json"  # retrain true (fairness_gap), cooldown_until 2026-12-04
MANIFEST_URI = "gs://boston-resilience-twin-data/manifests/2026-11-25.json"


def fixture(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def write(bucket: Path, relative: str, data: dict) -> None:
    path = bucket / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")


def decision(day: str, retrain: bool = True, **changes) -> dict:
    data = fixture(RETRAIN if retrain else QUIET)
    data["date"] = day
    data.update(changes)
    return data


def latest(bucket: Path, data: dict) -> None:
    write(bucket, "monitoring/decisions/latest.json", data)
    write(bucket, f"monitoring/decisions/{data['date']}.json", data)


def run(title: str = "Model", status: str = "completed", event: str = "workflow_dispatch",
        conclusion: str | None = None) -> dict:
    if conclusion is None:
        conclusion = "success" if status == "completed" else ""  # gh prints "" for a run not finished
    return {"status": status, "conclusion": conclusion, "displayTitle": title, "event": event,
            "url": "https://github.com/o/r/actions/runs/1", "createdAt": "2026-12-03T01:31:00Z"}


def dispatched_run(day: str, status: str = "completed", conclusion: str | None = None) -> dict:
    return run(f"Model: retrain, decision {day}: fairness_gap", status=status, conclusion=conclusion)


# --- The three cases of #163 ------------------------------------------------------------------------------


def test_no_retrain_no_dispatch(bucket):
    put_fixture(bucket, QUIET, "monitoring/decisions/latest.json")
    result = dispatch.plan(bucket, date(2026, 11, 27), [])
    assert result["dispatch"] is False
    assert result["why"] == "the decision says no retrain"
    assert result["decision_date"] == "2026-11-27"


def test_retrain_one_dispatch(bucket):
    put_fixture(bucket, RETRAIN, "monitoring/decisions/latest.json")
    put_fixture(bucket, "manifests/latest.json", "manifests/latest.json")
    result = dispatch.plan(bucket, date(2026, 12, 3), [run()])
    assert result == {
        "dispatch": True, "forced": False,
        "reason": "decision 2026-12-03: fairness_gap",
        "title": "Model: retrain, decision 2026-12-03: fairness_gap",
        "manifest": MANIFEST_URI, "decision_date": "2026-12-03",
        "why": "the decision says retrain",
    }


def test_forced_one_dispatch(bucket):
    put_fixture(bucket, QUIET, "monitoring/decisions/latest.json")
    result = dispatch.plan(bucket, date(2026, 11, 27), [], manual_reason="  new  labels\tafter the storm ")
    assert result["dispatch"] is True and result["forced"] is True
    assert result["reason"] == "manual 2026-11-27: new labels after the storm"
    assert result["title"] == "Model: retrain, manual 2026-11-27: new labels after the storm"
    assert result["manifest"] == ""  # no manifest in the bucket yet


def test_the_three_cases_through_the_command(bucket, tmp_path, capsys):
    """The CLI the workflow runs, once per case: the plans hold zero, one and one dispatch."""
    runs = tmp_path / "runs.json"
    runs.write_text("[]", encoding="utf-8")
    cases = [(QUIET, "2026-11-27", ""), (RETRAIN, "2026-12-03", ""), (QUIET, "2026-11-27", "a person's reason")]
    dispatches = []
    for name, today, reason in cases:
        put_fixture(bucket, name, "monitoring/decisions/latest.json")
        out = tmp_path / f"plan-{today}-{bool(reason)}.json"
        assert dispatch.main(["--bucket", str(bucket), "--today", today, "--runs", str(runs),
                              "--reason", reason, "--out", str(out)]) == 0
        dispatches.append(json.loads(out.read_text(encoding="utf-8"))["dispatch"])
    assert dispatches == [False, True, True]
    printed = capsys.readouterr().out.splitlines()
    assert printed[0] == "no dispatch: the decision says no retrain"
    assert printed[1].startswith("dispatch (decision 2026-12-03: fairness_gap)")
    assert printed[2].startswith("dispatch (manual 2026-11-27: a person's reason)")


# --- When the rule holds back ------------------------------------------------------------------------------


def test_no_decision_file(bucket):
    result = dispatch.plan(bucket, date(2026, 12, 3), [])
    assert result["dispatch"] is False
    assert "no decision file" in result["why"]


def test_a_stale_decision_is_never_acted_on(bucket):
    latest(bucket, decision("2026-12-03"))
    result = dispatch.plan(bucket, date(2026, 12, 4), [])
    assert result["dispatch"] is False
    assert "not today" in result["why"]


@pytest.mark.parametrize("status", ["in_progress", "queued", "waiting", "requested", "pending"])
def test_a_model_run_in_progress_blocks(bucket, status):
    latest(bucket, decision("2026-12-03"))
    result = dispatch.plan(bucket, date(2026, 12, 3), [run(status=status, event="push")])
    assert result["dispatch"] is False
    assert "in progress" in result["why"]


def test_finished_runs_do_not_block(bucket):
    latest(bucket, decision("2026-12-03"))
    runs = [run(status="completed", event="push"), run("Model: retrain, manual 2026-12-02: test")]
    assert dispatch.plan(bucket, date(2026, 12, 3), runs)["dispatch"] is True


def test_a_rerun_of_the_same_day_does_not_dispatch_again(bucket):
    latest(bucket, decision("2026-12-03"))
    result = dispatch.plan(bucket, date(2026, 12, 3), [dispatched_run("2026-12-03")])
    assert result["dispatch"] is False
    assert "already dispatched" in result["why"]


def test_only_dispatched_runs_count_as_dispatched(bucket):
    latest(bucket, decision("2026-12-03"))
    runs = [run("Model: retrain, decision 2026-12-03: fairness_gap", event="push")]
    assert dispatch.plan(bucket, date(2026, 12, 3), runs)["dispatch"] is True


@pytest.mark.parametrize("status, conclusion", [("completed", "success"), ("completed", "failure"),
                                                ("in_progress", ""), ("queued", "")])
def test_a_dispatch_that_ran_or_will_run_counts(bucket, status, conclusion):
    latest(bucket, decision("2026-12-03"))
    runs = [dispatched_run("2026-12-03", status=status, conclusion=conclusion)]
    assert "already dispatched" in dispatch.plan(bucket, date(2026, 12, 3), runs)["why"]


def test_a_cancelled_dispatch_is_retried(bucket):
    """A pending dispatch that a later push to main replaced never ran: the same date dispatches again."""
    latest(bucket, decision("2026-12-03"))
    runs = [dispatched_run("2026-12-03", conclusion="cancelled")]
    assert dispatch.plan(bucket, date(2026, 12, 3), runs)["dispatch"] is True


def test_a_cancelled_dispatch_opens_no_cooldown(bucket):
    write(bucket, "monitoring/decisions/2026-12-03.json", decision("2026-12-03", cooldown_until="2026-12-05"))
    latest(bucket, decision("2026-12-04"))
    runs = [dispatched_run("2026-12-03", conclusion="cancelled")]
    assert dispatch.plan(bucket, date(2026, 12, 4), runs)["dispatch"] is True


@pytest.mark.parametrize("title", ["Model: retrain, decision 2026-13-45: x", "Model: retrain, decision 2026-02-30: x"])
def test_a_title_whose_date_does_not_parse_is_skipped(bucket, title):
    """A hand-dispatched model.yml run with a reason like this one must not stop the plan every day."""
    latest(bucket, decision("2026-12-03"))
    result = dispatch.plan(bucket, date(2026, 12, 3), [run(title)])
    assert result["dispatch"] is True
    assert dispatch.dispatched_dates([run(title), dispatched_run("2026-12-01")]) == {date(2026, 12, 1)}


def test_a_decision_does_not_block_itself_with_its_own_cooldown(bucket):
    latest(bucket, decision("2026-12-03", cooldown_until="2026-12-10"))
    assert dispatch.plan(bucket, date(2026, 12, 3), [])["dispatch"] is True


def test_an_earlier_retrains_cooldown_blocks(bucket):
    write(bucket, "monitoring/decisions/2026-12-03.json", decision("2026-12-03", cooldown_until="2026-12-05"))
    latest(bucket, decision("2026-12-04", cooldown_until="2026-12-06"))
    result = dispatch.plan(bucket, date(2026, 12, 4), [dispatched_run("2026-12-03")])
    assert result["dispatch"] is False
    assert result["why"] == "inside the cooldown of an earlier retrain until 2026-12-05"


def test_the_cooldown_ends_on_its_date(bucket):
    write(bucket, "monitoring/decisions/2026-12-03.json", decision("2026-12-03", cooldown_until="2026-12-05"))
    latest(bucket, decision("2026-12-05"))
    assert dispatch.plan(bucket, date(2026, 12, 5), [dispatched_run("2026-12-03")])["dispatch"] is True


def test_an_undispatched_decisions_cooldown_does_not_block(bucket):
    write(bucket, "monitoring/decisions/2026-12-03.json", decision("2026-12-03", cooldown_until="2026-12-05"))
    latest(bucket, decision("2026-12-04"))
    assert dispatch.plan(bucket, date(2026, 12, 4), [])["dispatch"] is True


def test_the_newest_earlier_dispatch_decides_the_cooldown(bucket):
    """The 12-01 retrain's long cooldown is superseded by the 12-02 retrain's, which has ended."""
    write(bucket, "monitoring/decisions/2026-12-01.json", decision("2026-12-01", cooldown_until="2026-12-09"))
    write(bucket, "monitoring/decisions/2026-12-02.json", decision("2026-12-02", cooldown_until=None))
    latest(bucket, decision("2026-12-04"))
    runs = [dispatched_run("2026-12-01"), dispatched_run("2026-12-02")]
    assert dispatch.plan(bucket, date(2026, 12, 4), runs)["dispatch"] is True


def test_a_missing_earlier_file_looks_further_back(bucket):
    write(bucket, "monitoring/decisions/2026-12-01.json", decision("2026-12-01", cooldown_until="2026-12-09"))
    latest(bucket, decision("2026-12-04"))
    runs = [dispatched_run("2026-12-01"), dispatched_run("2026-12-02")]  # no 12-02 file in the bucket
    result = dispatch.plan(bucket, date(2026, 12, 4), runs)
    assert result["why"] == "inside the cooldown of an earlier retrain until 2026-12-09"


# --- Forced ----------------------------------------------------------------------------------------------


def forced_decision(day: str) -> dict:
    return decision(day, source="manual", forced=True, reasons=["manual"], cooldown_until=None)


def test_a_forced_decision_ignores_a_run_in_progress_and_the_cooldown(bucket):
    write(bucket, "monitoring/decisions/2026-12-03.json", decision("2026-12-03", cooldown_until="2026-12-09"))
    latest(bucket, forced_decision("2026-12-04"))
    runs = [dispatched_run("2026-12-03"), run(status="in_progress", event="push")]
    result = dispatch.plan(bucket, date(2026, 12, 4), runs)
    assert result["dispatch"] is True and result["forced"] is True
    assert result["reason"] == "decision 2026-12-04: manual"
    assert result["why"] == "the decision is forced"


def test_a_forced_decision_is_still_dispatched_once(bucket):
    latest(bucket, forced_decision("2026-12-04"))
    runs = [run("Model: retrain, decision 2026-12-04: manual")]
    assert dispatch.plan(bucket, date(2026, 12, 4), runs)["dispatch"] is False


def test_a_persons_reason_ignores_everything_that_holds_back(bucket):
    latest(bucket, decision("2026-12-03"))
    runs = [dispatched_run("2026-12-03", status="in_progress")]
    result = dispatch.plan(bucket, date(2026, 12, 3), runs, manual_reason="rerun after the label fix")
    assert result["dispatch"] is True and result["forced"] is True


@pytest.mark.parametrize("reason, message", [("x" * 201, "at most 200"), ("bad\x07bell", "control character")])
def test_a_bad_reason_is_refused(bucket, reason, message):
    with pytest.raises(dispatch.PlanError, match=message):
        dispatch.plan(bucket, date(2026, 12, 3), [], manual_reason=reason)


# --- Files that break the contract ----------------------------------------------------------------------------


def test_a_replay_decision_in_the_live_folder_is_an_error(bucket):
    latest(bucket, decision("2026-12-03", source="replay"))
    with pytest.raises(contracts.ContractError, match="replay"):
        dispatch.plan(bucket, date(2026, 12, 3), [])


def test_a_decision_that_breaks_its_schema_is_an_error(bucket):
    latest(bucket, decision("2026-12-03", reasons=[]))  # retrain true needs a reason
    with pytest.raises(contracts.ContractError, match="retrain-decision.schema.json"):
        dispatch.plan(bucket, date(2026, 12, 3), [])


def test_a_decision_that_is_not_json_is_an_error(bucket):
    (bucket / "monitoring/decisions/latest.json").write_text("{not json", encoding="utf-8")
    with pytest.raises(contracts.ContractError, match="not readable JSON"):
        dispatch.plan(bucket, date(2026, 12, 3), [])


def test_a_bad_manifest_fails_the_dispatch(bucket):
    latest(bucket, decision("2026-12-03"))
    write(bucket, "manifests/latest.json", {"contract": "manifest/v1"})
    with pytest.raises(contracts.ContractError, match="data-manifest.schema.json"):
        dispatch.plan(bucket, date(2026, 12, 3), [])


# --- The command's exit codes --------------------------------------------------------------------------------


def command(bucket: Path, tmp_path: Path, runs_text: str = "[]", today: str = "2026-12-03", reason: str = "") -> int:
    runs = tmp_path / "runs.json"
    runs.write_text(runs_text, encoding="utf-8")
    return dispatch.main(["--bucket", str(bucket), "--today", today, "--runs", str(runs),
                          "--reason", reason, "--out", str(tmp_path / "plan.json")])


@pytest.mark.parametrize("runs_text, today, reason", [
    ("[]", "12/03/2026", ""),             # not a date
    ("{not json", "2026-12-03", ""),      # runs file is not JSON
    ('{"runs": []}', "2026-12-03", ""),   # runs file is not a list
    ("[]", "2026-12-03", "x" * 201),      # reason too long
])
def test_the_command_exits_2_on_a_bad_argument(bucket, tmp_path, capsys, runs_text, today, reason):
    assert command(bucket, tmp_path, runs_text, today, reason) == 2
    assert "dispatch plan failed" in capsys.readouterr().err
    assert not (tmp_path / "plan.json").exists()


def test_the_command_exits_2_on_a_broken_contract_file(bucket, tmp_path):
    latest(bucket, decision("2026-12-03", source="replay"))
    assert command(bucket, tmp_path) == 2


def test_the_schemas_can_be_pointed_at(monkeypatch, tmp_path):
    monkeypatch.setenv("MONITORING_SCHEMAS", str(tmp_path))
    assert contracts.schemas_dir() == tmp_path


def test_missing_schemas_are_reported(monkeypatch, tmp_path):
    monkeypatch.delenv("MONITORING_SCHEMAS", raising=False)
    monkeypatch.setattr(contracts, "__file__", str(tmp_path / "a" / "contracts.py"))
    monkeypatch.setattr(contracts, "Path", lambda *parts: tmp_path.joinpath(*[str(p).lstrip("/") for p in parts]))
    with pytest.raises(FileNotFoundError, match="MONITORING_SCHEMAS"):
        contracts.schemas_dir()
