"""The evening brief (#173 part 3, ADR-044 decisions 1, 8 and 9): ask the agent service for the brief of
tomorrow's forecast, keep the evening's count of Gemini calls, and post the brief to Slack.

1. The cap (decision 8). Data-Pipeline/data/forecast/<as_of>/brief_calls.json counts the evening's Gemini
   calls. Before the request, the calls it may make are reserved: the smaller of brief_calls_per_request and
   what is left of brief_calls_per_evening (evening_run.csv). The count goes up by them and is written first,
   and the answer's model_calls then settles it. A request with no answer keeps its reservation, so the count
   can only run high. With nothing left, no request is sent. daily_pipeline runs one at a time
   (max_active_runs=1), so the file has one writer.
2. The request (decision 1). POST <agent_url>/brief as airflow-vm-sa, with an ID token for the service URL
   from the metadata server (forecast_scoring.id_token, as for /predict). It carries the forecast's date,
   data_version and model_version as score_forecast wrote them, the calls reserved, and dry_run false. It is
   sent once: the service may have spent Gemini calls on a request whose answer was lost.
3. The answer. `published` posts the brief's text and URI to Slack under its own title, the way the evening
   summary goes. Any other status, or no answer, fails the task with BriefError, and the failure alert names
   the status and the failures (decision 9: no fallback text). The forecast is published already, and
   nothing here changes it.

requests and google-auth are imported inside the functions that use them, so the DAG can import this module
at parse time.
"""

from __future__ import annotations

import json
import logging
from datetime import date, datetime, timezone
from pathlib import Path

import alerts
import evening_run
import forecast_scoring
from live_manifest import forecast_dir

REPO_ROOT = Path(__file__).resolve().parents[2]
CALLS_FILE = "brief_calls.json"
SETTINGS_FILE = "Data-Pipeline/config/evening_run.csv"
BRIEF_TITLE, BRIEF_ICON = "Daily brief", ":memo:"

log = logging.getLogger(__name__)


class BriefError(RuntimeError):
    """The evening's brief was not published; the message says why. The forecast is unaffected."""


def is_count(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


# ---- the cap (ADR-044 decision 8)


def calls_path(as_of: date, repo: Path = REPO_ROOT) -> Path:
    return forecast_dir(as_of, repo) / CALLS_FILE


def read_calls(path: Path) -> dict:
    """The evening's count, or a new one. A file this task did not write stops the request: a count it cannot
    read could hide calls already spent."""
    if not path.exists():
        return {"used": 0, "requests": []}
    try:
        count = json.loads(path.read_text(encoding="utf-8"))
        if not is_count(count["used"]) or not isinstance(count["requests"], list):
            raise ValueError
    except (ValueError, KeyError, TypeError):
        raise BriefError(f"{path} is not a call count this task wrote, so no brief is asked for; fix or delete "
                         "it (runbook, \"The evening run\")") from None
    return count


def write_calls(path: Path, count: dict) -> None:
    """Replace the file whole, so a crash mid-write leaves the last count, not half a file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    partial = path.with_name(path.name + ".partial")
    partial.write_text(json.dumps(count, indent=2) + "\n", encoding="utf-8")
    partial.replace(path)


# ---- the request (ADR-044 decision 1)


def ask(url: str, body: dict, timeout: int, bearer: str, session=None) -> dict:
    """POST the body to <url>/brief once. Returns the 200 answer, checked to be a brief answer."""
    import requests

    session = session or requests.Session()
    endpoint = f"{url}/brief"
    try:
        response = session.post(endpoint, json=body, headers={"Authorization": f"Bearer {bearer}"}, timeout=timeout)
    except (requests.ConnectionError, requests.Timeout) as e:
        raise BriefError(f"no answer from {endpoint}: {type(e).__name__}: {e}") from None
    detail = response.text[:500]
    if response.status_code in (401, 403):
        raise BriefError(f"{endpoint} refused the VM's identity (HTTP {response.status_code}); airflow-vm-sa needs "
                         f"roles/run.invoker on brt-agent (#173): {detail}")
    if response.status_code != 200:
        raise BriefError(f"{endpoint} answered HTTP {response.status_code}: {detail}")
    try:
        answer = response.json()
    except ValueError:
        raise BriefError(f"{endpoint} answered 200 with a body that is not JSON; is the agent's image deployed "
                         "(Agents/README.md, \"Deploy\")?") from None
    if not isinstance(answer, dict) or not isinstance(answer.get("status"), str) or not is_count(answer.get("model_calls")):
        raise BriefError(f"{endpoint} answered 200 with a body that is not a brief answer: {str(answer)[:300]}")
    return answer


# ---- Slack


def post_brief(text: str, uri: str, post=None) -> None:
    """The brief to the task log at INFO and to Slack under its own title, as alerts.send_summary posts the
    evening summary. The brief is stored already, so a post Slack refuses is a warning, not a failed task."""
    message = alerts.mask_secrets(f"{text}\n{uri}")
    log.info("BRIEF %s", message)
    url = alerts.slack_webhook()
    if url is None:
        log.warning("%s is not set: the brief is in the task log only", alerts.SLACK_WEBHOOK_ENV)
        return
    try:
        (post or alerts.post_to_slack)(url, message, title=BRIEF_TITLE, icon=BRIEF_ICON)
    except alerts.AlertNotSent as e:
        log.warning("the brief is stored (%s), but Slack did not take it: %s", uri, e)
        return
    log.info("brief sent to Slack")


# ---- the run


def run(as_of: date, result: dict, repo: Path = REPO_ROOT, config: evening_run.BriefSettings | None = None,
        token=None, session=None, post=None, now: datetime | None = None) -> dict:
    """Ask for the brief of score_forecast's `result` (the forecast of as_of + 1) and post it. Returns the
    agent's answer; raises BriefError when no brief was published."""
    config = config or evening_run.brief_settings()
    if not config.agent_url:
        raise BriefError(f"agent_url is blank in {SETTINGS_FILE}; set it to the brt-agent service URL (#173)")
    path = calls_path(as_of, repo)
    count = read_calls(path)
    left = config.calls_per_evening - count["used"]
    if left <= 0:
        raise BriefError(f"the evening's {config.calls_per_evening} Gemini calls are used ({path}), so no brief is "
                         "asked for; the forecast is published")
    try:
        bearer = (token or forecast_scoring.id_token)(config.agent_url)
    except forecast_scoring.ScoringError as e:  # no token: nothing is reserved
        raise BriefError(str(e)) from None

    reserved = min(config.calls_per_request, left)
    body = {"forecast_date": result["forecast_date"], "data_version": result["data_version"],
            "model_version": str(result["model_version"]), "max_model_calls": reserved, "dry_run": False}
    record = {"asked_at_utc": (now or datetime.now(timezone.utc)).isoformat(timespec="seconds"),
              "forecast_date": result["forecast_date"], "reserved": reserved, "model_calls": None, "status": None}
    count = {"used": count["used"] + reserved, "requests": [*count["requests"], record]}
    write_calls(path, count)

    answer = ask(config.agent_url, body, config.timeout_seconds, bearer, session)
    record.update(model_calls=answer["model_calls"], status=answer["status"])
    count["used"] += answer["model_calls"] - reserved
    write_calls(path, count)
    log.info("brt-agent answered %s after %d Gemini call(s); %d of the evening's %d calls are used",
             answer["status"], answer["model_calls"], count["used"], config.calls_per_evening)

    if answer["status"] != "published":
        failures = "; ".join(str(failure) for failure in answer.get("failures") or []) or "none named"
        raise BriefError(f"the brief for {result['forecast_date']} was not published: brt-agent answered "
                         f"{answer['status']} after {answer['model_calls']} Gemini call(s); failures: {failures}. "
                         "The forecast is published and unaffected")
    text, uri = answer.get("text"), answer.get("brief_uri")
    if not isinstance(text, str) or not text.strip() or not isinstance(uri, str) or not uri:
        raise BriefError(f"brt-agent answered published for {result['forecast_date']} without a text or a brief_uri")
    post_brief(text, uri, post)
    return answer
