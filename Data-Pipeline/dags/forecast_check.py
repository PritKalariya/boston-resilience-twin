"""The 20:00 check (#162, ADR-041): tomorrow's forecast file must be in the bucket.

daily_pipeline's evening run starts at 18:05 Boston and writes forecasts/<forecast_date>.parquet,
where forecast_date is the day after the run's as-of date. At 20:00 Boston this DAG looks for that
file and fails when it is missing. The failure alert (alerts.on_task_failure) then reaches Slack while
there is still time to rerun the evening. When tonight's daily_pipeline run is still queued or running,
the alert says so, since the file may yet come.

Unlike daily_pipeline, it is scheduled everywhere, and like every new DAG it starts paused: only
airflow-vm unpauses it (runbook, "The evening run"). It fails when BRT_EVENING_RUN is not 1, so a VM
whose containers lack the evening run's switch, and so run no evening run, is reported at 20:00
instead of going quiet. Keep it paused on a laptop.
"""

import logging
from datetime import date, timedelta

import pendulum
from airflow.sdk import CronTriggerTimetable, dag, get_current_context, task
from airflow.sdk.exceptions import AirflowFailException

import alerts  # Data-Pipeline/scripts, on PYTHONPATH (docker-compose.yaml)
import evening_run
import forecast_scoring
import pipeline_steps as steps

log = logging.getLogger("airflow.task")

# 20:00 in Boston time, about an hour after the evening run usually finishes (#162).
CHECK_SCHEDULE = CronTriggerTimetable("0 20 * * *", timezone="America/New_York")


def date_to_check() -> date:
    """Tomorrow's forecast date, from the Boston date this check runs on. Without the evening run's switch
    the check fails: on airflow-vm, the evening run is then off."""
    if not evening_run.live():
        raise AirflowFailException(
            f"{evening_run.LIVE_ENV} is not 1 in this container, so no evening run publishes a forecast here. "
            "On airflow-vm, recreate the containers from the rendered .env (runbook, \"The evening run\"); "
            "anywhere else, keep forecast_check paused (#162)")
    return steps.boston_date(get_current_context()["dag_run"].run_after) + timedelta(days=1)


def still_running() -> str:
    """A note for the alert when tonight's daily_pipeline run may still write the file."""
    active = get_current_context()["ti"].get_dr_count(dag_id="daily_pipeline", states=["queued", "running"])
    if not active:
        return ""
    return (f"; daily_pipeline still has {active} run queued or running, so the forecast may yet come: "
            "let it end before you rerun the evening")


@dag(
    dag_id="forecast_check",
    schedule=CHECK_SCHEDULE,
    start_date=pendulum.datetime(2026, 10, 1, tz="UTC"),
    catchup=False,
    max_active_runs=1,
    default_args={"on_failure_callback": alerts.on_task_failure},
    tags=["data-pipeline"],
    doc_md=__doc__,
)
def forecast_check():
    @task(doc_md="Fails, and so alerts, when tomorrow's forecast file is not in the bucket (forecast_scoring.check_forecast).")
    def check_forecast_file() -> str:
        day = date_to_check()
        try:
            uri = forecast_scoring.check_forecast(day)
        except forecast_scoring.ForecastMissing as e:
            raise forecast_scoring.ForecastMissing(f"{e}{still_running()}") from None
        log.info("tomorrow's forecast is in the bucket: %s", uri)
        return uri

    check_forecast_file()


forecast_check()
