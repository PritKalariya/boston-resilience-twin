"""The monitor workflow's Slack message (#163): "Retraining triggered" with the reason and the model run's link,
nothing on a quiet day, the failed step on a failure. Posting goes through a fake; nothing reaches Slack."""

from __future__ import annotations

import json

import pytest

from monitoring import notify

MONITOR = "https://github.com/o/r/actions/runs/9"
MODEL = "https://github.com/o/r/actions/runs/10"
PLAN = {"dispatch": True, "forced": False, "reason": "decision 2026-12-03: fairness_gap",
        "manifest": "gs://boston-resilience-twin-data/manifests/2026-12-02.json", "why": "the decision says retrain"}
QUIET = {"dispatch": False, "why": "the decision says no retrain"}


def test_a_dispatch_says_retraining_triggered_with_the_reason_and_the_link():
    assert notify.build_message(PLAN, "success", MODEL, MONITOR) == "\n".join([
        "Retraining triggered",
        "Reason: decision 2026-12-03: fairness_gap",
        f"Model run: {MODEL}",
        "Forced: no",
        "Manifest: gs://boston-resilience-twin-data/manifests/2026-12-02.json",
        f"Monitor run: {MONITOR}",
    ])


def test_a_quiet_day_sends_nothing():
    assert notify.build_message(QUIET, "success", "", MONITOR) is None


def test_a_dispatch_whose_run_was_not_found_still_says_so():
    message = notify.build_message({**PLAN, "forced": True, "manifest": ""}, "success", "", MONITOR)
    assert "Model run: not found yet; see the Model workflow runs" in message
    assert "Forced: yes" in message and "Manifest: none yet" in message


def test_a_failure_names_the_step():
    message = notify.build_message({}, "failure", "", MONITOR, "Plan the dispatch")
    assert message.splitlines() == ["Monitor workflow failed at: Plan the dispatch",
                                    "No retrain was dispatched", f"Monitor run: {MONITOR}"]


def test_a_failure_after_the_dispatch_says_the_retrain_runs():
    message = notify.build_message(PLAN, "failure", MODEL, MONITOR, "")
    assert message.splitlines()[:3] == ["Monitor workflow failed at: unknown (see the run)",
                                        "Retraining was triggered before the failure: decision 2026-12-03: fairness_gap",
                                        f"Model run: {MODEL}"]


def test_a_failure_after_the_dispatch_with_no_link_still_says_the_retrain_runs():
    """The run was not found (listing it failed): the message must not say no retrain was dispatched."""
    message = notify.build_message(PLAN, "failure", "", MONITOR, "Dispatch model.yml", dispatched=True)
    assert message.splitlines() == [
        "Monitor workflow failed at: Dispatch model.yml",
        "Retraining was triggered before the failure: decision 2026-12-03: fairness_gap",
        "Model run: not found; see the Model workflow runs, do not dispatch again",
        f"Monitor run: {MONITOR}",
    ]
    assert "No retrain was dispatched" not in message


def test_the_command_passes_dispatched_through(monkeypatch, plan_file, posts):
    monkeypatch.setenv(notify.WEBHOOK_ENV, "https://hooks.slack.invalid/x")
    argv = ["--plan", plan_file(PLAN), "--job-status", "failure", "--monitor-run-url", MONITOR,
            "--failed-step", "Dispatch model.yml", "--dispatched"]
    assert notify.main(argv) == 0
    assert "Retraining was triggered before the failure" in posts[0][1]["text"]


def test_slack_control_characters_are_escaped():
    message = notify.build_message({**PLAN, "reason": "manual 2026-12-03: <b> & co"}, "success", MODEL, MONITOR)
    assert "manual 2026-12-03: &lt;b&gt; &amp; co" in message


@pytest.fixture
def plan_file(tmp_path):
    def write(plan):
        path = tmp_path / "plan.json"
        path.write_text(json.dumps(plan), encoding="utf-8")
        return str(path)
    return write


@pytest.fixture
def posts(monkeypatch):
    sent = []
    monkeypatch.setattr(notify, "post", lambda url, payload: sent.append((url, payload)))
    return sent


def args(plan, status="success", *extra):
    return ["--plan", plan, "--job-status", status, "--model-run-url", MODEL, "--monitor-run-url", MONITOR, *extra]


def test_the_command_posts_a_dispatch(monkeypatch, plan_file, posts, capsys):
    monkeypatch.setenv(notify.WEBHOOK_ENV, "https://hooks.slack.invalid/x")
    assert notify.main(args(plan_file(PLAN))) == 0
    assert posts[0][0] == "https://hooks.slack.invalid/x"
    assert posts[0][1]["text"].startswith("Retraining triggered")
    assert "hooks.slack.invalid" not in capsys.readouterr().out  # the webhook is never printed


@pytest.mark.parametrize("plan, status, extra, printed", [
    (QUIET, "success", [], "quiet day"),
    (PLAN, "cancelled", [], "cancelled"),
    (PLAN, "success", ["--dry-run"], "dry run"),
])
def test_the_command_stays_quiet(monkeypatch, plan_file, posts, capsys, plan, status, extra, printed):
    monkeypatch.setenv(notify.WEBHOOK_ENV, "https://hooks.slack.invalid/x")
    assert notify.main(args(plan_file(plan), status, *extra)) == 0
    assert posts == []
    assert printed in capsys.readouterr().out


def test_a_failed_dry_run_still_reports(monkeypatch, plan_file, posts):
    monkeypatch.setenv(notify.WEBHOOK_ENV, "https://hooks.slack.invalid/x")
    assert notify.main(args(plan_file(PLAN), "failure", "--dry-run", "--failed-step", "Grade")) == 0
    assert posts[0][1]["text"].startswith("Monitor workflow failed at: Grade")


def test_a_missing_plan_on_a_failure_still_reports(monkeypatch, tmp_path, posts):
    monkeypatch.setenv(notify.WEBHOOK_ENV, "https://hooks.slack.invalid/x")
    assert notify.main(args(str(tmp_path / "absent.json"), "failure", "--failed-step", "Build the Monitoring image")) == 0
    assert "No retrain was dispatched" in posts[0][1]["text"]


@pytest.mark.parametrize("webhook, printed", [("", "is empty"), ("http://plain.invalid", "not an https URL")])
def test_a_missing_or_bad_webhook_warns(monkeypatch, plan_file, posts, capsys, webhook, printed):
    monkeypatch.setenv(notify.WEBHOOK_ENV, webhook)
    assert notify.main(args(plan_file(PLAN))) == 0
    assert posts == []
    assert printed in capsys.readouterr().out


def test_a_slack_outage_never_fails_the_run(monkeypatch, plan_file, capsys):
    monkeypatch.setenv(notify.WEBHOOK_ENV, "https://hooks.slack.invalid/x")

    def broken(url, payload):
        raise OSError("down")

    monkeypatch.setattr(notify, "post", broken)
    assert notify.main(args(plan_file(PLAN))) == 0
    assert "Slack post failed (OSError)" in capsys.readouterr().out


def test_a_plan_that_is_not_an_object_is_treated_as_no_plan(tmp_path):
    path = tmp_path / "plan.json"
    path.write_text("[1, 2]", encoding="utf-8")
    assert notify.read_plan(path) == {}


def test_post_sends_json_to_the_url(monkeypatch):
    seen = {}

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def read(self):
            return b"ok"

    def fake_urlopen(request, timeout):
        seen.update(url=request.full_url, body=json.loads(request.data), method=request.get_method(), timeout=timeout)
        return Response()

    monkeypatch.setattr(notify.urllib.request, "urlopen", fake_urlopen)
    notify.post("https://hooks.slack.invalid/x", {"text": "hi"})
    assert seen == {"url": "https://hooks.slack.invalid/x", "body": {"text": "hi"}, "method": "POST",
                    "timeout": notify.TIMEOUT_SECONDS}
