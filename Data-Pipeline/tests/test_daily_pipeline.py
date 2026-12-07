"""The DAGs in Data-Pipeline/dags as Airflow parses them (DagBag), and daily_pipeline's wiring (#16, #22, #34, #36, #38).

Airflow comes from the Airflow image, not requirements.txt, so these tests run in that image
(`docker compose run --rm --build test`) and skip in a plain Python environment. The test
service sets BRT_TEST_SERVICE=1, which turns the skip into a failure, so CI cannot pass
without running them.

The checks read pipeline_steps' tables (SCRIPTS, LOCAL, PLANNED, NETWORK and each step's
files), not lists of task ids, so a step that #6, #8 or #16 adds is checked without
editing this file.
"""

import logging
import os
import re
from pathlib import Path

import pytest

import alerts
import pipeline_steps as steps

DAGS = Path(__file__).resolve().parents[1] / "dags"
FULL = steps.DateRange()
DEFINES_A_DAG = re.compile(r"^@dag\b|\bDAG\(", re.MULTILINE)  # a file that builds a DAG, not a helper
EVENING_TASKS = ("write_manifest", "score_forecast", "evening_summary")  # the evening run, in order (#162)
BRIEF = "evening_brief"  # the evening brief, beside the summary (#173, ADR-044)
HISTORY = "write_history"  # the history file, beside the scoring (#239)
_BAGS: dict = {}


def dag_bag_class():
    """Airflow's DagBag, imported only when a test needs it (see airflow_logging_is_put_back).
    In the test service a missing Airflow fails the test; elsewhere the test skips."""
    if os.environ.get("BRT_TEST_SERVICE") != "1":
        pytest.importorskip("airflow.sdk", reason="needs Airflow: docker compose run --rm --build test")
    from airflow.dag_processing.dagbag import DagBag

    return DagBag


def dag_bag(folder: Path):
    """A DagBag of folder, built once per folder. safe_mode=False imports every .py file, even one
    without the words "airflow" and "dag" that Airflow's quick scan would skip unseen."""
    key = str(folder)
    if key not in _BAGS:
        _BAGS[key] = dag_bag_class()(dag_folder=key, safe_mode=False)
    return _BAGS[key]


@pytest.fixture(scope="module", autouse=True)
def airflow_logging_is_put_back():
    # Importing Airflow and parsing DAGs set the root logger to INFO and give it a stdout
    # handler. Both are put back after this module, so later tests (caplog) see the logging
    # they expect. pytest's own capture handlers are left alone.
    root = logging.getLogger()
    level, before = root.level, list(root.handlers)
    yield
    root.setLevel(level)
    for handler in root.handlers[:]:
        if handler not in before and not type(handler).__module__.startswith("_pytest"):
            root.removeHandler(handler)


@pytest.fixture
def bag():
    # Built inside a test, so conftest.py's network block covers parsing: a DAG file that
    # reached the network at import time would fail here.
    return dag_bag(DAGS)


@pytest.fixture
def dag(bag):
    assert not bag.import_errors, bag.import_errors
    return bag.dags["daily_pipeline"]


def upstream_of(dag, task_id: str) -> set[str]:
    """Every task that runs before task_id, directly or through others."""
    seen, todo = set(), [task_id]
    while todo:
        for task in dag.get_task(todo.pop()).upstream_task_ids:
            if task not in seen:
                seen.add(task)
                todo.append(task)
    return seen


def real_steps(dag) -> list[str]:
    """The daily_pipeline tasks that run a step (pipeline_steps.step_plan knows their files)."""
    return sorted(task.task_id for task in dag.tasks if task.task_id in steps.SCRIPTS or task.task_id in steps.LOCAL)


def plans(dag, step: str) -> list[steps.StepPlan]:
    """A step's plans as the DAG runs it: one per legacy year when the task is mapped over the years (#37)."""
    if dag.get_task(step).is_mapped:
        return [steps.step_plan(step, FULL, year=year) for year in FULL.legacy_years]
    return [steps.step_plan(step, FULL)]


def writes(dag, step: str) -> list[Path]:
    """What a step writes: its data_out and, for a download, the folders it fills. Downloads add to
    their folders and keep history, so they list no data_out (pipeline_steps, #7)."""
    out = []
    for plan in plans(dag, step):
        out += plan.files.data_out
        if step in steps.NETWORK:
            out += [Path(value) for flag, value in zip(plan.args, plan.args[1:]) if flag in ("--raw-dir", "--out-dir")]
    return out


def reads(dag, step: str) -> list[Path]:
    """Every input a step checks before it runs (data_in and config_in)."""
    return [path for plan in plans(dag, step) for path in plan.files.data_in + plan.files.config_in]


def within(path: Path, output: Path) -> bool:
    return path == output or output in path.parents


def test_every_dag_file_imports_without_errors(bag):
    # Syntax and import errors, cycles and a dag_id used twice all land in import_errors.
    assert not bag.import_errors, "\n\n".join(f"{file}:\n{error}" for file, error in bag.import_errors.items())


def test_every_dag_file_defines_a_dag(bag):
    files = {path.name for path in DAGS.glob("*.py") if DEFINES_A_DAG.search(path.read_text(encoding="utf-8"))}
    loaded = {Path(dag.fileloc).name for dag in bag.dags.values()}
    assert files, f"no DAG files found in {DAGS}"
    assert files <= loaded, f"these files build no DAG when Airflow parses them: {sorted(files - loaded)}"


def test_dag_ids_are_unique_across_files():
    seen: dict[str, str] = {}
    for path in sorted(DAGS.glob("*.py")):
        for dag_id in dag_bag(path).dag_ids:
            assert dag_id not in seen, f"dag_id {dag_id!r} is in both {seen[dag_id]} and {path.name}"
            seen[dag_id] = path.name


def test_the_pipeline_and_the_smoke_test_are_there(bag):
    assert {"daily_pipeline", "hello"} <= set(bag.dag_ids)


def test_every_real_step_and_placeholder_is_one_task(dag):
    ids = [task.task_id for task in dag.tasks]
    assert len(ids) == len(set(ids))
    assert set(ids) == (set(steps.SCRIPTS) | set(steps.LOCAL) | set(steps.PLANNED)
                        | {"check_range", "push_data", *EVENING_TASKS, BRIEF, HISTORY})


def test_every_task_runs_after_the_range_check_and_the_run_ends_with_the_push_and_the_evening_ends(dag):
    # Anything else at the start would run before the params are checked. Four ends: the push, after the
    # history steps, and the evening run's summary (#162), brief (#173) and history file (#239). The push
    # does not wait for forecast_rows, whose file is not a DVC output (#160).
    assert [task.task_id for task in dag.roots] == ["check_range"]
    assert sorted(task.task_id for task in dag.leaves) == [BRIEF, "evening_summary", "push_data", HISTORY]
    assert "forecast_rows" not in upstream_of(dag, "push_data")


def test_the_evening_run_writes_the_manifest_then_scores_then_sums_up(dag):
    # The manifest names the validated labels and features and the rows file; scoring reads the manifest.
    # It waits for neither the push nor the reports, so a failed report or push cannot stop the forecast (#162).
    before_manifest = upstream_of(dag, "write_manifest")
    assert {"validate_processed", "forecast_rows"} <= before_manifest
    assert not {"push_data", "schema_and_statistics", "bias_slicing"} & before_manifest
    for before, after in zip(EVENING_TASKS, EVENING_TASKS[1:]):
        assert before in upstream_of(dag, after), f"{after} must run after {before}"


def test_each_step_runs_after_the_steps_that_write_its_inputs(dag):
    # Read from each step's plan: for example combine_311 after both 311 parsers, the per-year
    # legacy files before merge_legacy_311, and every download before the step that reads it.
    names = real_steps(dag)
    written = {step: writes(dag, step) for step in names}
    missing = []
    for step in names:
        before = upstream_of(dag, step)
        for path in reads(dag, step):
            for writer, outputs in written.items():
                if writer != step and writer not in before and any(within(path, out) for out in outputs):
                    missing.append(f"{step} reads {path.relative_to(steps.REPO)}, which {writer} writes, but can run before it")
    assert not missing, "\n".join(missing)


def test_the_feature_table_runs_after_every_download_it_reads(dag):
    before = upstream_of(dag, "feature_table")
    assert {"ingest_noaa_logan", "ingest_tides", "ingest_open_meteo", "ingest_alert_history",
            "ingest_static_layers", "daily_counts"} <= before
    assert "surge_labels" not in before  # labels and features run side by side after the counts


def test_only_the_ingest_tasks_retry_with_the_shared_backoff(dag):
    for task in dag.tasks:
        if task.task_id in steps.NETWORK:
            assert task.retries == steps.RETRIES, task.task_id
            assert task.retry_delay == steps.RETRY_DELAY, task.task_id
            assert task.retry_exponential_backoff == steps.RETRY_BACKOFF, task.task_id
            assert task.max_retry_delay == steps.MAX_RETRY_DELAY, task.task_id
        else:
            assert task.retries == 0, f"{task.task_id} retries, but only network tasks may (pipeline_steps.NETWORK)"


def test_every_task_sends_the_failure_alert(dag):
    for task in dag.tasks:
        callbacks = task.on_failure_callback
        callbacks = callbacks if isinstance(callbacks, (list, tuple)) else [callbacks]
        assert alerts.on_task_failure in callbacks, task.task_id


def test_exactly_the_six_heavy_tasks_use_the_heavy_memory_pool(dag):
    # ADR-031: one slot, so these never overlap. The pool itself is created by airflow-init.
    # The evening run (#162) added forecast_rows (ADR-041) and validate_processed (ADR-048).
    heavy = {
        "ingest_alert_history",
        "ingest_static_layers",
        "validate_processed",
        "schema_and_statistics",
        "bias_slicing",
        "forecast_rows",
    }
    assert {task.task_id for task in dag.tasks if task.pool == "heavy_memory"} == heavy
    assert all(task.pool != "heavy_memory" for task in dag.tasks if task.task_id not in heavy)


def test_in_the_pool_the_forecast_rows_go_before_the_two_reports(dag):
    # ADR-048: if validate_processed takes the slot first, forecast_rows and the two reports are all ready when
    # it ends, and Airflow runs the one with the highest priority weight. Under the default rule, downstream,
    # that is the task's own weight plus all its downstream tasks' (Airflow 3.3.2, task/priority_strategy.py).
    # The forecast waits for forecast_rows, so the reports must not outrank it.
    def weight(task_id):
        task = dag.get_task(task_id)
        assert task.weight_rule == "downstream"
        downstream = task.get_flat_relative_ids(upstream=False)
        return task.priority_weight + sum(dag.get_task(other).priority_weight for other in downstream)

    assert weight("forecast_rows") > max(weight("schema_and_statistics"), weight("bias_slicing"))


def test_the_alert_history_runs_after_the_nws_snapshot_it_is_checked_against(dag):
    assert "ingest_nws_alerts" in upstream_of(dag, "ingest_alert_history")


def test_tomorrows_rows_come_after_the_features_and_the_push_does_not_wait_for_them(dag):
    assert "feature_table" in upstream_of(dag, "forecast_rows")
    assert "forecast_rows" not in upstream_of(dag, "push_data")


def test_every_task_of_a_run_reads_the_as_of_date_of_its_run_after(bag, monkeypatch):
    import importlib.util
    from datetime import date, datetime, timezone
    from types import SimpleNamespace

    spec = importlib.util.spec_from_file_location("daily_pipeline_for_test", DAGS / "daily_pipeline.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    params = {"start": "2015-01-01", "end": None, "as_of": None}
    started = datetime(2026, 11, 24, 23, 5, tzinfo=timezone.utc)  # 18:05 in Boston; later tasks run after UTC midnight
    # A run for an earlier as-of date is not that evening's run (#160 review): its snapshot is from later.
    for conf, as_of, evening in (({}, date(2026, 11, 24), True), ({"as_of": "2026-11-20"}, date(2026, 11, 20), False)):
        run = SimpleNamespace(conf=conf, run_after=started)
        monkeypatch.setattr(module, "get_current_context", lambda: {"params": params, "dag_run": run})
        days = module.run_range()
        assert (days.as_of, days.evening, days.is_full) == (as_of, evening, True)
    noon = SimpleNamespace(conf={}, run_after=datetime(2026, 11, 24, 17, 0, tzinfo=timezone.utc))
    monkeypatch.setattr(module, "get_current_context", lambda: {"params": params, "dag_run": noon})
    assert not module.run_range().evening


# ---- the evening run (#162) ----

def test_on_the_vm_it_runs_every_day_at_1805_boston(monkeypatch):
    # airflow-vm's .env sets BRT_EVENING_RUN=1. A fresh parse with it set, since the schedule is chosen
    # when the file is parsed.
    import pendulum

    monkeypatch.setenv("BRT_EVENING_RUN", "1")
    fresh = dag_bag_class()(dag_folder=str(DAGS / "daily_pipeline.py"), safe_mode=False)
    assert not fresh.import_errors, fresh.import_errors
    dag = fresh.dags["daily_pipeline"]
    assert (dag.timetable.expression, dag.timetable.timezone) == ("5 18 * * *", "America/New_York")
    assert dag.catchup is False and dag.max_active_runs == 1
    # The scheduler's own timetable for that expression: 18:05 Boston in winter (EST) and in summer (EDT).
    from airflow.timetables.base import TimeRestriction
    from airflow.timetables.trigger import CronTriggerTimetable

    scheduler = CronTriggerTimetable(dag.timetable.expression, timezone=dag.timetable.timezone)
    for earliest, expected in ((pendulum.datetime(2026, 12, 1, 12, tz="UTC"), pendulum.datetime(2026, 12, 1, 23, 5, tz="UTC")),
                               (pendulum.datetime(2026, 7, 1, 12, tz="UTC"), pendulum.datetime(2026, 7, 1, 22, 5, tz="UTC"))):
        restriction = TimeRestriction(earliest=earliest, latest=None, catchup=True)
        assert scheduler.next_dagrun_info(last_automated_data_interval=None, restriction=restriction).run_after == expected


def test_off_the_vm_it_is_triggered_by_hand(dag):
    # The test service, CI and a laptop do not set BRT_EVENING_RUN, so a full run never starts on its own there.
    assert type(dag.timetable).__name__ == "NullTimetable"


def test_the_evening_tasks_publish_only_in_the_evening_run_on_the_vm(bag, monkeypatch):
    import importlib.util
    from datetime import datetime, timezone
    from types import SimpleNamespace

    from airflow.sdk.exceptions import AirflowSkipException

    spec = importlib.util.spec_from_file_location("daily_pipeline_for_live_test", DAGS / "daily_pipeline.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    params = {"start": "2015-01-01", "end": None, "as_of": None}

    def triggered(run_after, conf=None):
        run = SimpleNamespace(conf=conf or {}, run_after=run_after, start_date=run_after)  # started when due
        monkeypatch.setattr(module, "get_current_context", lambda: {"params": params, "dag_run": run})

    evening = datetime(2026, 11, 24, 23, 5, tzinfo=timezone.utc)  # 18:05 in Boston
    triggered(evening)
    monkeypatch.delenv("BRT_EVENING_RUN", raising=False)
    with pytest.raises(AirflowSkipException, match="BRT_EVENING_RUN is not 1"):
        module.live_evening()
    monkeypatch.setenv("BRT_EVENING_RUN", "1")
    assert module.live_evening().as_of.isoformat() == "2026-11-24"
    for run_after, conf in ((datetime(2026, 11, 24, 17, 0, tzinfo=timezone.utc), None),  # noon in Boston
                            (evening, {"as_of": "2026-11-20"})):  # back-dated: not that evening's run
        triggered(run_after, conf)
        with pytest.raises(AirflowSkipException, match="not the evening run"):
            module.live_evening()
    # A slice in the evening: forecast_rows writes no rows for it, so it publishes nothing either.
    triggered(evening, {"start": "2025-01-01", "end": "2025-12-31"})
    with pytest.raises(AirflowSkipException, match="is not the full build"):
        module.live_evening()


def test_an_evening_run_that_starts_after_midnight_publishes_nothing(bag, monkeypatch):
    # With catchup off, Airflow 3.3.2 still starts the newest missed 18:05 once its scheduler is up
    # (airflow/timetables/trigger.py), so a VM started the next day runs the evening before. Its run_after keeps it
    # that evening's run, but its downloads come from after midnight, so it publishes nothing (#162). A run that had
    # ended starts again when a task of it is cleared, so the same rule covers a rerun after midnight.
    import importlib.util
    from datetime import datetime, timezone
    from types import SimpleNamespace

    from airflow.sdk.exceptions import AirflowSkipException

    spec = importlib.util.spec_from_file_location("daily_pipeline_for_late_test", DAGS / "daily_pipeline.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    params = {"start": "2015-01-01", "end": None, "as_of": None}
    monkeypatch.setenv("BRT_EVENING_RUN", "1")

    def started(start_date):
        due = datetime(2026, 12, 3, 23, 5, tzinfo=timezone.utc)  # 18:05 in Boston on Dec 3
        run = SimpleNamespace(conf={}, run_after=due, start_date=start_date)
        monkeypatch.setattr(module, "get_current_context", lambda: {"params": params, "dag_run": run})

    for start_date, boston in ((datetime(2026, 12, 4, 5, 0, tzinfo=timezone.utc), "2026-12-04 00:00"),  # midnight
                               (datetime(2026, 12, 4, 22, 6, tzinfo=timezone.utc), "2026-12-04 17:06")):  # next day
        started(start_date)
        with pytest.raises(AirflowSkipException, match=re.escape(
                f"the evening run of 2026-12-03, due at 2026-12-03 18:05 Boston, started at {boston} Boston, "
                "not before 2026-12-04 00:00 Boston, so its downloads are not that evening's")):
            module.live_evening()
    started(datetime(2026, 12, 4, 4, 59, tzinfo=timezone.utc))  # 23:59 in Boston on Dec 3: still that evening
    assert module.live_evening().as_of.isoformat() == "2026-12-03"


def test_a_summary_slack_refuses_is_a_warning_not_a_failed_run(bag, monkeypatch, caplog):
    import importlib.util
    from datetime import datetime, timezone

    spec = importlib.util.spec_from_file_location("daily_pipeline_for_summary_test", DAGS / "daily_pipeline.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    def refused(message, post=None):
        raise alerts.AlertNotSent("Slack refused the alert: HTTP 500")

    monkeypatch.setattr(alerts, "send_summary", refused)
    monkeypatch.setattr(module, "log", logging.getLogger("evening_summary_test"))  # airflow.task may not propagate
    result = {"forecast_date": "2026-11-25", "flagged": ["Dorchester"], "units": 24, "model_version": "1",
              "model_run_id": "148f88ce519341f4b8570db162e4877b", "data_version": "sha256:" + "0" * 64,
              "forecast_uri": "gs://boston-resilience-twin-data/forecasts/2026-11-25.parquet"}
    with caplog.at_level(logging.WARNING):
        module.send_evening_summary(result, datetime(2026, 11, 24, 23, 5, tzinfo=timezone.utc))  # no raise
    assert "the forecast is published (gs://boston-resilience-twin-data/forecasts/2026-11-25.parquet)" in caplog.text
    assert "HTTP 500" in caplog.text


def test_the_brief_follows_the_scoring_beside_the_summary_and_is_never_retried(dag):
    # The brief is of the forecast score_forecast wrote. It does not wait for the summary, so a brief that fails
    # cannot hold up the summary, and a retry would spend more of the evening's Gemini calls (#173, ADR-044).
    brief = dag.get_task(BRIEF)
    assert brief.upstream_task_ids == {"score_forecast"}
    assert "evening_summary" not in upstream_of(dag, BRIEF)
    assert brief.retries == 0


def test_the_history_file_follows_the_manifest_and_holds_up_nothing(dag):
    # It counts the labels the manifest names, so it takes the manifest's data_version (#239). Nothing waits
    # for it, so a history that fails cannot hold up the forecast, the summary or the brief. It is light (eight
    # label columns), so it stays out of the heavy_memory pool (ADR-031).
    history = dag.get_task(HISTORY)
    assert history.upstream_task_ids == {"write_manifest"}
    assert history.downstream_task_ids == set()
    assert history.retries == 0 and history.pool != "heavy_memory"


# ---- the 20:00 check (#162) ----

def test_the_check_is_one_task_at_2000_boston_that_alerts_when_it_fails(bag):
    # Scheduled everywhere and started paused, so only airflow-vm, which unpauses it, runs it. It must not go
    # quiet when the evening run's switch is missing (ADR-041).
    check = bag.dags["forecast_check"]
    assert [task.task_id for task in check.tasks] == ["check_forecast_file"]
    callbacks = check.tasks[0].on_failure_callback
    assert alerts.on_task_failure in (callbacks if isinstance(callbacks, (list, tuple)) else [callbacks])
    assert check.tasks[0].retries == 0  # a missing file at 20:00 is the alert itself
    assert (check.timetable.expression, check.timetable.timezone) == ("0 20 * * *", "America/New_York")


def forecast_check_module(name: str):
    import importlib.util

    spec = importlib.util.spec_from_file_location(name, DAGS / "forecast_check.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_check_looks_for_tomorrows_file_and_fails_without_the_switch(bag, monkeypatch):
    from datetime import date, datetime, timezone
    from types import SimpleNamespace

    from airflow.sdk.exceptions import AirflowFailException

    module = forecast_check_module("forecast_check_for_test")
    # 20:00 in Boston on 2026-11-24 is 01:00 UTC on the 25th: the file to find is the 25th's.
    run = SimpleNamespace(run_after=datetime(2026, 11, 25, 1, 0, tzinfo=timezone.utc))
    monkeypatch.setattr(module, "get_current_context", lambda: {"dag_run": run})
    monkeypatch.delenv("BRT_EVENING_RUN", raising=False)
    with pytest.raises(AirflowFailException, match="BRT_EVENING_RUN is not 1 in this container"):
        module.date_to_check()
    monkeypatch.setenv("BRT_EVENING_RUN", "1")
    assert module.date_to_check() == date(2026, 11, 25)


def test_a_missing_file_says_when_tonights_run_is_still_going(bag, monkeypatch):
    from types import SimpleNamespace

    module = forecast_check_module("forecast_check_for_running_test")
    asked = []

    def counting(active):
        def get_dr_count(dag_id, states):
            asked.append((dag_id, sorted(states)))
            return active
        return {"ti": SimpleNamespace(get_dr_count=get_dr_count)}

    monkeypatch.setattr(module, "get_current_context", lambda: counting(1))
    assert "daily_pipeline still has 1 run queued or running, so the forecast may yet come" in module.still_running()
    monkeypatch.setattr(module, "get_current_context", lambda: counting(0))
    assert module.still_running() == ""
    assert asked == [("daily_pipeline", ["queued", "running"])] * 2
