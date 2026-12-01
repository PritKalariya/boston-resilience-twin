"""The monitor workflow's Slack message (#163).

Runs on the runner, not in the image: it needs the webhook and nothing else does. Standard library only,
so the runner's Python runs it with no install. The webhook is read from SLACK_ALERT_WEBHOOK, the secret
model.yml uses; its value is never printed.

- A dispatched retrain: "Retraining triggered", with the reason and a link to the model run.
- A quiet day (no dispatch): no message.
- A failed run: one message naming the step, so a broken monitor is not mistaken for a quiet day. When
  model.yml was dispatched before the failure (`--dispatched`, the dispatch step's output), it says so,
  with or without the model run's link, so nobody forces a second retrain.
- A dry run (the workflow's `dry_run` input) that succeeds: no message, since nothing was dispatched.

Empty webhook or a Slack outage: a warning, exit 0. Slack never fails the run.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.request
from pathlib import Path

WEBHOOK_ENV = "SLACK_ALERT_WEBHOOK"
TIMEOUT_SECONDS = 10


def escape(text: str) -> str:
    """Slack's control characters, & first (as Model-Development/scripts/steps/step_notify.py)."""
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def read_plan(path: Path) -> dict:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def build_message(plan: dict, job_status: str, model_run_url: str, monitor_run_url: str,
                  failed_step: str = "", dispatched: bool = False) -> str | None:
    """The message to send, or None on a quiet day. `dispatched`: model.yml was dispatched in this run."""
    dispatched = dispatched or (bool(plan.get("dispatch")) and bool(model_run_url))
    if job_status != "success":
        lines = [f"Monitor workflow failed at: {failed_step.strip() or 'unknown (see the run)'}",
                 f"Monitor run: {monitor_run_url}"]
        if dispatched:
            lines.insert(1, f"Retraining was triggered before the failure: {plan.get('reason') or 'see the run'}")
            lines.insert(2, f"Model run: {model_run_url or 'not found; see the Model workflow runs, do not dispatch again'}")
        else:
            lines.insert(1, "No retrain was dispatched")
        return escape("\n".join(lines))
    if not plan.get("dispatch"):
        return None
    lines = [
        "Retraining triggered",
        f"Reason: {plan.get('reason')}",
        f"Model run: {model_run_url or 'not found yet; see the Model workflow runs'}",
        f"Forced: {'yes' if plan.get('forced') else 'no'}",
        f"Manifest: {plan.get('manifest') or 'none yet'}",
        f"Monitor run: {monitor_run_url}",
    ]
    return escape("\n".join(lines))


def post(url: str, payload: dict) -> None:
    request = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"),
                                     headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:
        response.read()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Post the monitor workflow's result to Slack (#163).")
    parser.add_argument("--plan", required=True, help="the plan JSON from monitoring.dispatch (may be missing)")
    parser.add_argument("--job-status", required=True, choices=["success", "failure", "cancelled"])
    parser.add_argument("--model-run-url", default="", help="the dispatched model.yml run, when found")
    parser.add_argument("--monitor-run-url", required=True)
    parser.add_argument("--failed-step", default="")
    parser.add_argument("--dry-run", action="store_true", help="a dry run: no message unless it failed")
    parser.add_argument("--dispatched", action="store_true", help="model.yml was dispatched in this run")
    args = parser.parse_args(argv)
    if args.job_status == "cancelled":
        print("no Slack message for a cancelled run")
        return 0
    if args.dry_run and args.job_status == "success":
        print("dry run: nothing was dispatched, no Slack message")
        return 0
    message = build_message(read_plan(Path(args.plan)), args.job_status, args.model_run_url,
                            args.monitor_run_url, args.failed_step, args.dispatched)
    if message is None:
        print("quiet day: no retrain dispatched, no Slack message")
        return 0
    webhook = os.environ.get(WEBHOOK_ENV, "").strip()
    if not webhook:
        print(f"::warning::{WEBHOOK_ENV} is empty: no Slack message sent. It would have said:\n{message}")
        return 0
    if not webhook.startswith("https://"):
        print(f"::warning::{WEBHOOK_ENV} is not an https URL: no Slack message sent")
        return 0
    try:
        post(webhook, {"text": message})
    except Exception as exc:  # a Slack outage never fails the run
        print(f"::warning::Slack post failed ({type(exc).__name__}); the run result is unchanged")
        return 0
    print(f"Slack message sent:\n{message}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
