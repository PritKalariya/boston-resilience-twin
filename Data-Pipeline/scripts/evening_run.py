"""The evening run's switch and settings (#162, and the brief's, #173).

live(): whether this machine runs the live evening run. Only airflow-vm's .env sets BRT_EVENING_RUN=1
(Deployment/terraform/startup.sh renders it; ADR-041), and docker-compose.yaml passes it into the
Airflow containers, as 0 where .env does not set it. On airflow-vm daily_pipeline also runs on its
18:05 schedule. Anywhere else (a laptop, CI, the test service) it is triggered by hand and the evening
tasks skip, so a grader's run of daily_pipeline needs no cloud. forecast_check is scheduled everywhere
but starts paused, and fails without the switch, so a VM that lost it alerts at 20:00.

settings(): Data-Pipeline/config/evening_run.csv (setting, value, options, note), checked:
- predict_url: the brt-model Cloud Run service (#161, ADR-038) whose POST /predict the run calls,
  and the audience of the ID token it sends. The scoring task fails, naming the setting, if it is
  ever blank.
- predict_timeout_seconds: how long one request may take, a cold start included.
- predict_retry_waits_seconds: the waits before each retry of a 429, 500, 502, 503 or 504, a timeout, a
  lost connection or a metadata server that does not answer for the ID token, separated by ";".

brief_settings(): the same file's rows for the evening brief (#173, ADR-044), which agent_brief.py reads:
- agent_url: the brt-agent Cloud Run service whose POST /brief the run calls, and the audience of its ID
  token. The brief task fails, naming the setting, if it is ever blank.
- agent_timeout_seconds: how long the one request may take, above the service's own 300 s timeout.
- brief_calls_per_request and brief_calls_per_evening: the Gemini calls one request may make and the
  evening's cap (ADR-044 decision 8).

summary_text(): the one Slack message a night, from what forecast_scoring.score returns: the
forecast date, how many neighborhoods are flagged and which, the model version, and the run time.

Standard library only, so the DAG imports it at parse time for free.
"""

from __future__ import annotations

import csv
import os
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

REPO_ROOT = Path(__file__).resolve().parents[2]
BOSTON = ZoneInfo("America/New_York")
LIVE_ENV = "BRT_EVENING_RUN"
SETTINGS_PATH = REPO_ROOT / "Data-Pipeline" / "config" / "evening_run.csv"
SETTINGS = ("predict_url", "predict_timeout_seconds", "predict_retry_waits_seconds")
BRIEF_SETTINGS = ("agent_url", "agent_timeout_seconds", "brief_calls_per_request", "brief_calls_per_evening")


class SettingsError(ValueError):
    """evening_run.csv is missing a setting or holds a value the run cannot use."""


@dataclass(frozen=True)
class Settings:
    predict_url: str  # no trailing slash; "" fails the scoring task, which names the setting
    timeout_seconds: int
    retry_waits: tuple[int, ...]


@dataclass(frozen=True)
class BriefSettings:
    agent_url: str  # no trailing slash; "" fails the brief task, which names the setting
    timeout_seconds: int
    calls_per_request: int
    calls_per_evening: int


def live() -> bool:
    return os.environ.get(LIVE_ENV, "").strip() == "1"


def summary_text(result: dict, started: datetime, finished: datetime) -> str:
    """The evening summary for Slack. `result` is forecast_scoring.score's return value; `started`
    is when the DAG run started and `finished` when the summary is written, both with a time zone."""
    flagged = result["flagged"]
    which = f": {', '.join(flagged)}" if flagged else ""
    minutes = max(0, round((finished - started).total_seconds() / 60))
    day = date.fromisoformat(result["forecast_date"])
    return "\n".join([
        f"Forecast for {day:%a %Y-%m-%d}: {len(flagged)} of {result['units']} neighborhoods flagged{which}.",
        f"Model version {result['model_version']} (MLflow run {result['model_run_id'][:8]}), "
        f"data version {result['data_version'][:15]}...",
        f"The evening run started at {started.astimezone(BOSTON):%H:%M} Boston time and took {minutes} min.",
        result["forecast_uri"],
    ])


def whole_number(name: str, text: str, minimum: int) -> int:
    try:
        value = int(text)
    except ValueError:
        raise SettingsError(f"{name} must be a whole number, not {text!r}") from None
    if value < minimum:
        raise SettingsError(f"{name} must be {minimum} or more, not {value}")
    return value


def read_values(path: Path, names: tuple[str, ...]) -> dict[str, str]:
    """The file's setting -> value pairs; each of `names` must be there."""
    # utf-8-sig, as pipeline_steps reads its CSVs: a file saved by a Windows editor may start with a BOM.
    with open(path, newline="", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        if not {"setting", "value"} <= set(reader.fieldnames or []):
            raise SettingsError(f"{path.name} needs the columns setting and value")
        values: dict[str, str] = {}
        for row in reader:
            name = (row["setting"] or "").strip()
            if name in values:
                raise SettingsError(f"{path.name} repeats the setting {name}")
            values[name] = (row["value"] or "").strip()
    missing = [name for name in names if name not in values]
    if missing:
        raise SettingsError(f"{path.name} is missing settings {missing}")
    return values


def https_url(name: str, text: str) -> str:
    url = text.rstrip("/")
    if url and not url.startswith("https://"):
        raise SettingsError(f"{name} must be an https:// URL, not {url!r}")
    return url


def settings(path: Path = SETTINGS_PATH) -> Settings:
    values = read_values(path, SETTINGS)
    waits = values["predict_retry_waits_seconds"]
    return Settings(
        predict_url=https_url("predict_url", values["predict_url"]),
        timeout_seconds=whole_number("predict_timeout_seconds", values["predict_timeout_seconds"], 1),
        retry_waits=tuple(whole_number("predict_retry_waits_seconds", part.strip(), 0) for part in waits.split(";"))
        if waits else (),
    )


def brief_settings(path: Path = SETTINGS_PATH) -> BriefSettings:
    values = read_values(path, BRIEF_SETTINGS)
    return BriefSettings(
        agent_url=https_url("agent_url", values["agent_url"]),
        timeout_seconds=whole_number("agent_timeout_seconds", values["agent_timeout_seconds"], 1),
        calls_per_request=whole_number("brief_calls_per_request", values["brief_calls_per_request"], 1),
        calls_per_evening=whole_number("brief_calls_per_evening", values["brief_calls_per_evening"], 1),
    )
