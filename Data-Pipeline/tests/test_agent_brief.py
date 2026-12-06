"""The evening brief (#173 part 3, ADR-044 decisions 1, 8 and 9): the evening's call count, the one request to
brt-agent, its answer and the Slack post. The token, brt-agent (FakeAgent) and Slack are fakes; no network."""

import json
import logging
from datetime import date, datetime, timezone

import pytest
import requests

import agent_brief
import alerts
import forecast_scoring
from evening_run import BriefSettings

AS_OF = date(2026, 11, 25)
URL = "https://brt-agent-fd5hb7c3ia-ue.a.run.app"
CONFIG = BriefSettings(agent_url=URL, timeout_seconds=330, calls_per_request=3, calls_per_evening=10)
RESULT = {"forecast_date": "2026-11-26", "flagged": ["Dorchester"], "units": 24, "model_version": "1",
          "model_run_id": "148f88ce519341f4b8570db162e4877b", "data_version": "sha256:" + "7" * 64,
          "forecast_uri": "gs://boston-resilience-twin-data/forecasts/2026-11-26.parquet"}
TEXT = "Advisory forecast for tomorrow, for human review. Dorchester is flagged, at 0.19 against 0.096."
BRIEF_URI = "gs://boston-resilience-twin-data/forecasts/2026-11-26.brief.json"
WEBHOOK = "https://hooks.slack.com/services/T0000/B0000/abcdefghijkl"
NOW = datetime(2026, 11, 25, 23, 40, tzinfo=timezone.utc)


def answer(status="published", model_calls=1, failures=(), text=TEXT, uri=BRIEF_URI):
    published = status == "published"
    return {"status": status, "forecast_date": "2026-11-26", "brief_uri": uri if published else None,
            "text": text if published else None, "failures": list(failures), "model_calls": model_calls}


class FakeResponse:
    def __init__(self, status_code, body):
        self.status_code = status_code
        self.text = body if isinstance(body, str) else json.dumps(body)

    def json(self):
        return json.loads(self.text)


class FakeAgent:
    """brt-agent's POST /brief, in place of the requests session: each request gets the next reply, an answer or
    an exception. `used_when_sent` is the count file's `used` at the moment each request went out."""

    def __init__(self, *replies, calls_file=None):
        self.replies = list(replies)
        self.requests = []
        self.calls_file = calls_file
        self.used_when_sent = []

    def post(self, url, **kwargs):
        self.requests.append({"url": url, **kwargs})
        if self.calls_file is not None:
            self.used_when_sent.append(json.loads(self.calls_file.read_text(encoding="utf-8"))["used"])
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply


class Slack:
    def __init__(self, refuse=False):
        self.posts = []
        self.refuse = refuse

    def __call__(self, url, message, title, icon):
        if self.refuse:
            raise alerts.AlertNotSent("Slack refused the alert: HTTP 500 Internal Server Error")
        self.posts.append({"url": url, "message": message, "title": title, "icon": icon})


@pytest.fixture(autouse=True)
def webhook(monkeypatch):
    monkeypatch.setenv(alerts.SLACK_WEBHOOK_ENV, WEBHOOK)


def ask(tmp_path, *replies, used=None, config=CONFIG, token=None, slack=None):
    """One run of the brief task against tmp_path's evening folder. Returns the answer or the BriefError, the
    fakes and the count file's contents afterwards."""
    path = agent_brief.calls_path(AS_OF, tmp_path)
    if used is not None:
        agent_brief.write_calls(path, {"used": used, "requests": []})
    agent, slack = FakeAgent(*replies, calls_file=path), slack or Slack()
    try:
        got = agent_brief.run(AS_OF, RESULT, repo=tmp_path, config=config,
                              token=token or (lambda audience: f"id-token-for-{audience}"), session=agent,
                              post=slack, now=NOW)
    except agent_brief.BriefError as e:
        got = e
    try:
        count = json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):  # no file, or one a test wrote broken on purpose
        count = None
    return got, agent, slack, count


def test_a_published_brief_is_posted_and_its_calls_counted(tmp_path):
    got, agent, slack, count = ask(tmp_path, FakeResponse(200, answer(model_calls=1)))
    assert got["status"] == "published"
    [request] = agent.requests
    assert request["url"] == f"{URL}/brief" and request["timeout"] == 330
    # The ID token's audience is the service URL, Cloud Run's default (ADR-044 decision 1).
    assert request["headers"] == {"Authorization": f"Bearer id-token-for-{URL}"}
    assert request["json"] == {"forecast_date": "2026-11-26", "data_version": RESULT["data_version"],
                               "model_version": "1", "max_model_calls": 3, "dry_run": False}
    assert slack.posts == [{"url": WEBHOOK, "message": f"{TEXT}\n{BRIEF_URI}", "title": "Daily brief",
                            "icon": ":memo:"}]
    assert count == {"used": 1, "requests": [{"asked_at_utc": "2026-11-25T23:40:00+00:00",
                                              "forecast_date": "2026-11-26", "reserved": 3, "model_calls": 1,
                                              "status": "published"}]}


def test_the_calls_are_reserved_before_the_request_is_sent(tmp_path):
    _, agent, _, _ = ask(tmp_path, FakeResponse(200, answer(model_calls=1)), used=2)
    assert agent.used_when_sent == [5]  # 2 already used, and the 3 this request may make


@pytest.mark.parametrize("lost", [requests.ConnectionError("Connection reset by peer"), requests.Timeout("read timed out")])
def test_a_lost_answer_keeps_its_reservation(tmp_path, lost):
    got, _, slack, count = ask(tmp_path, lost)
    assert isinstance(got, agent_brief.BriefError)
    assert f"no answer from {URL}/brief: {type(lost).__name__}" in str(got)
    # The service may have spent the calls, so the count keeps them: it can only run high (decision 8).
    assert count["used"] == 3 and count["requests"][0]["status"] is None
    assert slack.posts == []


def test_a_brief_that_is_not_published_fails_naming_the_status_and_the_failures(tmp_path):
    failures = ["sentence 2 names a number that no claim holds", "the critic: claim c4 does not match its source"]
    got, _, slack, count = ask(tmp_path, FakeResponse(200, answer("rejected", 3, failures)))
    assert isinstance(got, agent_brief.BriefError)
    assert str(got) == ("the brief for 2026-11-26 was not published: brt-agent answered rejected after 3 Gemini "
                        "call(s); failures: sentence 2 names a number that no claim holds; the critic: claim c4 does "
                        "not match its source. The forecast is published and unaffected")
    assert count["used"] == 3 and count["requests"][0]["status"] == "rejected"
    assert slack.posts == []  # no fallback text (decision 9)


def test_a_service_without_the_critic_fails_and_counts_no_call(tmp_path):
    got, _, _, count = ask(tmp_path, FakeResponse(200, answer("no_critic", 0, ["the critic (D20) is not installed"])))
    assert "brt-agent answered no_critic after 0 Gemini call(s); failures: the critic (D20)" in str(got)
    assert count["used"] == 0  # settled to what the answer says it spent


def test_the_cap_limits_what_a_request_may_ask_for(tmp_path):
    got, agent, _, count = ask(tmp_path, FakeResponse(200, answer(model_calls=2)), used=8)
    assert got["status"] == "published"
    assert agent.requests[0]["json"]["max_model_calls"] == 2  # what is left of the evening's 10
    assert count["used"] == 10


def test_a_spent_cap_sends_no_request_and_gets_no_token(tmp_path):
    got, agent, _, count = ask(tmp_path, used=10, token=lambda audience: pytest.fail("no token is needed"))
    assert isinstance(got, agent_brief.BriefError)
    assert str(got).startswith("the evening's 10 Gemini calls are used (")
    assert agent.requests == [] and count["used"] == 10


def test_a_rerun_adds_to_the_evenings_count(tmp_path):
    ask(tmp_path, FakeResponse(200, answer("rejected", 3, ["a cause word: because"])))
    got, agent, _, count = ask(tmp_path, FakeResponse(200, answer(model_calls=2)))
    assert got["status"] == "published"
    assert agent.used_when_sent == [6]
    assert count["used"] == 5 and [r["status"] for r in count["requests"]] == ["rejected", "published"]


@pytest.mark.parametrize("written", ["not json", '{"used": -1, "requests": []}', '{"used": true, "requests": []}',
                                     '{"requests": []}', '{"used": 2, "requests": {}}'])
def test_a_count_this_task_did_not_write_stops_the_request(tmp_path, written):
    path = agent_brief.calls_path(AS_OF, tmp_path)
    path.parent.mkdir(parents=True)
    path.write_text(written, encoding="utf-8")
    got, agent, _, _ = ask(tmp_path, FakeResponse(200, answer()))
    assert isinstance(got, agent_brief.BriefError) and "is not a call count this task wrote" in str(got)
    assert agent.requests == []
    assert path.read_text(encoding="utf-8") == written  # left for a person to look at


def test_a_token_failure_reserves_nothing(tmp_path):
    def no_token(audience):
        raise forecast_scoring.TokenUnavailable(f"could not reach the metadata server for an ID token for {audience}")

    got, agent, _, count = ask(tmp_path, token=no_token)
    assert str(got) == f"could not reach the metadata server for an ID token for {URL}"
    assert agent.requests == [] and count is None


@pytest.mark.parametrize("reply, message", [
    (FakeResponse(403, "Forbidden"), "refused the VM's identity (HTTP 403); airflow-vm-sa needs roles/run.invoker on brt-agent"),
    (FakeResponse(502, {"detail": "no credentials: DefaultCredentialsError"}), "answered HTTP 502: {\"detail\": \"no credentials"),
    # The placeholder image Terraform starts the service on answers any path with a web page.
    (FakeResponse(200, "<!doctype html><title>Congratulations</title>"), "not JSON; is the agent's image deployed"),
    (FakeResponse(200, {"detail": "not a brief"}), "a body that is not a brief answer"),
    (FakeResponse(200, answer(text="  ")), "answered published for 2026-11-26 without a text or a brief_uri"),
])
def test_an_answer_that_is_not_a_published_brief_fails_the_task(tmp_path, reply, message):
    got, _, slack, count = ask(tmp_path, reply)
    assert isinstance(got, agent_brief.BriefError) and message in str(got)
    assert slack.posts == [] and count["requests"][0]["reserved"] == 3


def test_a_blank_agent_url_fails_naming_the_setting(tmp_path):
    got, agent, _, _ = ask(tmp_path, config=BriefSettings("", 330, 3, 10))
    assert str(got) == ("agent_url is blank in Data-Pipeline/config/evening_run.csv; set it to the brt-agent service "
                        "URL (#173)")
    assert agent.requests == []


def test_a_brief_slack_refuses_is_a_warning_not_a_failed_task(tmp_path, caplog):
    with caplog.at_level(logging.WARNING):
        got, _, _, _ = ask(tmp_path, FakeResponse(200, answer()), slack=Slack(refuse=True))
    assert got["status"] == "published"
    assert f"the brief is stored ({BRIEF_URI}), but Slack did not take it: Slack refused the alert: HTTP 500" in caplog.text


def test_without_a_webhook_the_brief_stays_in_the_task_log(tmp_path, monkeypatch, caplog):
    monkeypatch.delenv(alerts.SLACK_WEBHOOK_ENV)
    with caplog.at_level(logging.INFO):
        got, _, slack, _ = ask(tmp_path, FakeResponse(200, answer()))
    assert got["status"] == "published" and slack.posts == []
    assert f"BRIEF {TEXT}" in caplog.text and "SLACK_ALERT_WEBHOOK is not set: the brief is in the task log only" in caplog.text
