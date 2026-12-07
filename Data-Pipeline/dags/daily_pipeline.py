"""Daily pipeline: ingestion, processing and validation, one task per module (#22).

On airflow-vm, whose .env sets BRT_EVENING_RUN=1, it runs every day at 18:05
Boston (#162, ADR-041); everywhere else it is triggered by hand. Params, both
inclusive: start (2015-01-01 or later) and end (empty: through the latest
data). The defaults are the full build, written to Data-Pipeline/data/interim/
and processed/. Any other range is a slice, written to
Data-Pipeline/data/slices/<start>_<end>/. Every run reads Data-Pipeline/data/raw/,
which the ingest tasks refresh first, for any range.

as_of (#160): the Boston date the run forecasts from, by default the Boston date
of the run's run_after (when it was triggered or scheduled), so every task of a
run reads one date even when the run crosses UTC midnight. A run triggered from
that date's 18:00 cutoff up to midnight is an evening run: ingest_alert_history
checks the IEM pull against ingest_nws_alerts' snapshot, ingest_open_meteo
stores the evening GFS answer, and forecast_rows writes tomorrow's rows to
Data-Pipeline/data/forecast/<as_of>/features.parquet. Any other run skips them.

Twenty-one tasks run pipeline scripts: the two 311 downloads (#6), the five
weather, tide and Open-Meteo downloads (#7, #8), the alert history, labels
and features (#16), bias_slicing (#32) and forecast_rows (#160). parse_legacy_311 runs once per
legacy year, at most LEGACY_PARALLEL at a time (4 unless .env sets it), and
merge_legacy_311 joins the years (#37). No task is a placeholder now; a new one
listed in pipeline_steps.PLANNED logs the issue that builds it until its script
is in pipeline_steps.SCRIPTS. push_data, last after the history steps, pushes
the DVC-tracked data to the team remote (dvc_push.py, #19); without bucket
access it logs `dvc push skipped: ...` and succeeds, except on airflow-vm, where
it fails (#162). The push does not wait for forecast_rows: the rows file is not
a DVC output.

The evening run (#162, ADR-041) follows validate_processed and forecast_rows,
and waits for neither the push nor the reports, so a failed report or push does
not stop the forecast: write_manifest uploads the evening's three files and
writes manifests/<as_of>.json, score_forecast sends tomorrow's rows to the model
service and writes forecasts/<forecast_date>.parquet, and evening_summary posts
one Slack summary. The three publish only in the full build's evening run on
airflow-vm, and only when that run started before 00:00 Boston on the forecast
day; they skip everywhere else, so a run on a laptop or in CI needs no cloud.
Airflow starts a missed 18:05 as soon as its scheduler is up, so a VM started
the next day runs the evening before, and that run publishes nothing
(live_evening). The forecast_check DAG looks for the forecast file at 20:00.

The evening brief (#173, ADR-044) follows score_forecast beside the summary:
evening_brief asks the agent service brt-agent for the brief of tomorrow's
forecast, within the evening's cap on Gemini calls, and posts it to Slack
(agent_brief.py). It skips where the other evening tasks skip, and is never
retried: a brief that is not published fails it, and its alert names why.

The history file (#239) follows write_manifest beside the scoring:
write_history counts the labels the manifest names, up to its
last_final_label_date, into forecasts/history.json, which the map page's
History tab reads (history_file.py, docs/contracts/history-file.md). It skips
where the other evening tasks skip, and nothing waits for it, so a history that
fails alerts but holds up neither the forecast, the summary nor the brief.

Every task logs its run id, rows in and rows out (#36). The ingest tasks retry
twice, about 5 to 10 minutes and then 10 to 15 minutes apart (exponential
backoff with a random spread); the others fail at once. A missing or empty
input fails at once even in an ingest task, since a retry cannot fix it. A
task that fails for good sends the W3-3 alert (alerts.py): to its log, and to
Slack when SLACK_ALERT_WEBHOOK is set (#34).
"""

import dataclasses
import logging
from datetime import datetime, time, timedelta, timezone

import pendulum
from airflow.sdk import CronTriggerTimetable, Param, dag, get_current_context, task
from airflow.sdk.exceptions import AirflowFailException, AirflowSkipException

import agent_brief  # Data-Pipeline/scripts, on PYTHONPATH (docker-compose.yaml)
import alerts
import dvc_push
import evening_run
import forecast_scoring
import history_file
import live_manifest
import pipeline_steps as steps

log = logging.getLogger("airflow.task")

# Tasks that share the one-slot heavy_memory pool: runbook "Memory budget on airflow-vm", ADR-031.
# The evening run (#162) added forecast_rows (ADR-041) and validate_processed (ADR-048). Those two start
# together once the features are written, and side by side they took the host under ADR-031's 450 MiB line
# on 2026-12-04 and 2026-12-05.
HEAVY_MEMORY_TASKS = frozenset(
    {
        "ingest_alert_history",
        "ingest_static_layers",
        "validate_processed",
        "schema_and_statistics",
        "bias_slicing",
        "forecast_rows",
    }
)
HEAVY_MEMORY_POOL = "heavy_memory"
# 18:05 in Boston time, so the run keeps its local time across daylight saving changes (#162). Only
# airflow-vm runs on it; a laptop or CI, where BRT_EVENING_RUN is not 1, triggers the DAG by hand.
EVENING_SCHEDULE = CronTriggerTimetable("5 18 * * *", timezone="America/New_York")


def run_range() -> steps.DateRange:
    """The run's date range and as-of date, the same in every task of the run. Conf keys are checked
    too, so a misspelled key fails the run."""
    context = get_current_context()
    dag_run = context["dag_run"]
    days = steps.DateRange.from_params({**context["params"], **(dag_run.conf or {})}, run_after=dag_run.run_after)
    return dataclasses.replace(days, evening=steps.is_evening(dag_run.run_after, days.as_of))


def live_evening() -> steps.DateRange:
    """The run's range when this is the full build's evening run on airflow-vm, started before 00:00 Boston
    on the forecast day. Anything else skips the task:
    - a laptop or CI, where BRT_EVENING_RUN is not 1;
    - a daytime or back-dated run, which is not that evening's run;
    - an evening run that started at or after that midnight, whose downloads come from after the evening.
      With catchup off, Airflow still starts the newest missed 18:05 as soon as its scheduler is up, so a
      VM started the next day runs the evening before, and so does a DAG unpaused before 18:05. A run
      that had ended starts again when a task of it is cleared;
    - a slice, for which forecast_rows writes no rows.
    So nothing is published but the evening's forecast (#162)."""
    days = run_range()
    if not evening_run.live():
        raise AirflowSkipException(f"{evening_run.LIVE_ENV} is not 1 on this machine, so nothing is published (#162)")
    if not days.evening:
        raise AirflowSkipException(f"not the evening run of {days.as_of}, so nothing is published (#162)")
    # The scheduler sets start_date when the run starts (models/dagrun.py, DagRun.set_state), and the CLI's
    # tasks test and dags test set it when they create their run, so a running task always has one.
    run = get_current_context()["dag_run"]
    midnight = datetime.combine(days.as_of + timedelta(days=1), time(), steps.BOSTON)
    if run.start_date >= midnight:
        raise AirflowSkipException(
            f"the evening run of {days.as_of}, due at {boston_time(run.run_after)}, started at "
            f"{boston_time(run.start_date)}, not before {boston_time(midnight)}, so its downloads are not that "
            "evening's and nothing is published (#162)"
        )
    if not days.is_full:
        raise AirflowSkipException(f"the slice {days.label} is not the full build, so nothing is published (#162)")
    return days


def boston_time(moment: datetime) -> str:
    return f"{moment.astimezone(steps.BOSTON):%Y-%m-%d %H:%M} Boston"


def send_evening_summary(result: dict, started: datetime) -> None:
    """The evening's one Slack summary. The forecast is already published, so a summary Slack refuses is
    logged as a warning instead of failing the run, which could lead someone to rerun the evening for
    nothing (#162)."""
    try:
        alerts.send_summary(evening_run.summary_text(result, started, datetime.now(timezone.utc)))
    except alerts.AlertNotSent as e:
        log.warning("the forecast is published (%s), but Slack did not take the summary: %s", result["forecast_uri"], e)


def run_id() -> str:
    return get_current_context()["run_id"]


def retries(step: str) -> dict:
    """Retry settings for a task: only the ones that fetch from the network retry."""
    if step not in steps.NETWORK:
        return {}
    return {
        "retries": steps.RETRIES,
        "retry_delay": steps.RETRY_DELAY,
        "retry_exponential_backoff": steps.RETRY_BACKOFF,
        "max_retry_delay": steps.MAX_RETRY_DELAY,
    }


@dag(
    dag_id="daily_pipeline",
    schedule=EVENING_SCHEDULE if evening_run.live() else None,
    start_date=pendulum.datetime(2026, 10, 1, tz="UTC"),
    catchup=False,
    max_active_runs=1,
    default_args={"on_failure_callback": alerts.on_task_failure},
    tags=["data-pipeline"],
    doc_md=__doc__,
    params={
        "start": Param(
            steps.FIRST_DAY.isoformat(),
            type="string",
            format="date",
            title="Start date",
            description="First day, inclusive. 2015-01-01 or later.",
        ),
        "end": Param(
            None,
            type=["null", "string"],
            format="date",
            title="End date",
            description="Last day, inclusive. Empty: through the latest data.",
        ),
        "as_of": Param(
            None,
            type=["null", "string"],
            format="date",
            title="As-of date",
            description="The Boston date the run forecasts from (tomorrow is the day after). "
            "Empty: the Boston date when the run was triggered.",
        ),
    },
)
def daily_pipeline():
    @task
    def check_range() -> list[int]:
        """Checks the params and returns the legacy years the run parses."""
        days = run_range()
        kind = "full build" if days.is_full else "slice"
        log.info(
            "%s %s, as of %s%s: legacy years %s, outputs in %s",
            kind, days.label, days.as_of, " (evening run)" if days.evening else "",
            days.legacy_years, steps.run_paths(days).interim.parent,
        )
        steps.log_task(run_id(), "check_range", None, None)
        return days.legacy_years

    @task
    def run(step: str, year: int | None = None) -> None:
        try:
            steps.run_step(step, run_range(), run_id=run_id(), year=year)
        except steps.InputError as e:
            # A missing or empty input stays missing: fail now instead of retrying.
            raise AirflowFailException(str(e)) from e

    @task
    def push_data() -> None:
        # Needs .git, .dvc and .dvcignore mounted at the repo root (docker-compose.yaml).
        # dvc_push logs the push or the skip; a skip still succeeds, except on airflow-vm, where a lost
        # bucket fails the task instead (#162).
        dvc_push.push(steps.REPO, require_access=evening_run.live())
        steps.log_task(run_id(), "push_data", None, None)

    @task(doc_md="Uploads the evening's three files and writes manifests/<as_of>.json (live_manifest.py, #162).")
    def write_manifest() -> str:
        days = live_evening()
        version = live_manifest.write_manifest(days.as_of, run_id())
        steps.log_task(run_id(), "write_manifest", None, None)
        return version

    @task(doc_md="Scores tomorrow's rows on the model service and writes the forecast file (forecast_scoring.py, #162).")
    def score_forecast() -> dict:
        days = live_evening()
        result = forecast_scoring.score(days.as_of)
        steps.log_task(run_id(), "score_forecast", None, result["units"])
        return result

    @task(doc_md="Counts the labels the manifest names into forecasts/history.json (history_file.py, #239).")
    def write_history(version: str) -> None:
        days = live_evening()
        result = history_file.write_history(days.as_of, version)
        steps.log_task(run_id(), "write_history", result["label_rows"], result["days"])

    @task(doc_md="Posts the evening's one summary to Slack (evening_run.summary_text, #162).")
    def evening_summary(result: dict) -> None:
        live_evening()
        send_evening_summary(result, get_current_context()["dag_run"].start_date)
        steps.log_task(run_id(), "evening_summary", None, None)

    @task(doc_md="Asks brt-agent for the brief of tomorrow's forecast and posts it to Slack (agent_brief.py, #173).")
    def evening_brief(result: dict) -> None:
        days = live_evening()
        agent_brief.run(days.as_of, result)
        steps.log_task(run_id(), "evening_brief", None, None)

    @task
    def planned(issue: str) -> None:
        log.warning("Placeholder until %s: nothing ran for %s", issue, run_range().label)
        steps.log_task(run_id(), get_current_context()["ti"].task_id, 0, 0)

    def real(step: str):
        if step in steps.SCRIPTS:
            doc = f"Runs {steps.SCRIPTS[step]}.py."
        else:
            doc = "Joins the per-year legacy files with legacy_311.read_years' rule (#37)."
        pool = {"pool": HEAVY_MEMORY_POOL} if step in HEAVY_MEMORY_TASKS else {}
        return run.override(task_id=step, doc_md=doc, **retries(step), **pool)(step)

    def todo(step: str):
        issue = steps.PLANNED[step]
        return planned.override(task_id=step, doc_md=f"Placeholder until {issue}.", **retries(step))(issue)

    ingest = {
        step: real(step) if step in steps.SCRIPTS else todo(step)
        for step in (
            "ingest_legacy_311",
            "ingest_new_311",
            "ingest_noaa_logan",
            "ingest_nws_forecasts",
            "ingest_nws_alerts",
            "ingest_tides",
            "ingest_open_meteo",
        )
    }
    # One after the other, legacy first: both write the 311 schedule state (#6).
    ingest["ingest_legacy_311"] >> ingest["ingest_new_311"]
    years = check_range()
    static = real("ingest_static_layers")
    alert_history = real("ingest_alert_history")
    raw_checked = real("validate_raw")
    # One task per legacy year, side by side (#37); merge_legacy_311 joins them.
    parse_legacy = run.override(
        task_id="parse_legacy_311",
        doc_md="Runs legacy_311.py for one year; the years run side by side (#37).",
        max_active_tis_per_dagrun=steps.LEGACY_PARALLEL,
    ).partial(step="parse_legacy_311").expand(year=years)
    merged = real("merge_legacy_311")
    parse_new = real("parse_new_311")
    combined = real("combine_311")
    counts = real("daily_counts")
    validated = real("validate_processed")

    years >> [*ingest.values(), static, alert_history] >> raw_checked
    # An evening run checks the alert pull against this snapshot (ADR-014), so the snapshot comes first.
    ingest["ingest_nws_alerts"] >> alert_history
    raw_checked >> [parse_legacy, parse_new]
    parse_legacy >> merged
    [merged, parse_new] >> combined
    [combined, static] >> real("spatial_join") >> counts
    features = real("feature_table")
    counts >> [real("surge_labels"), features] >> validated
    validated >> [real("schema_and_statistics"), real("bias_slicing")] >> push_data()
    # The rows file is not a DVC output (write_manifest uploads it), so the push does not wait for it.
    rows = real("forecast_rows")
    features >> rows
    # The evening run (#162): the manifest names the validated labels and features and tomorrow's rows (it
    # uploads all three itself), scoring reads the manifest, and the summary reports the forecast. It waits
    # for neither the push nor the reports, so a failed report or push does not stop the forecast. Each task
    # skips off airflow-vm, outside the evening run and on a slice.
    manifest = write_manifest()
    [validated, rows] >> manifest
    scored = score_forecast()
    manifest >> scored
    evening_summary(scored)
    # The brief (#173) also follows the scoring, beside the summary, so a brief that fails cannot hold up the
    # summary. It has no retries: a retry would spend more of the evening's Gemini calls (agent_brief.py).
    evening_brief(scored)
    # The history file (#239) counts the labels the manifest names, beside the scoring. Nothing waits for it, so a
    # history that fails cannot hold up the forecast, the summary or the brief.
    write_history(manifest)


daily_pipeline()
