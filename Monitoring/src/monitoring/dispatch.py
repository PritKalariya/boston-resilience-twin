"""Whether the monitor workflow dispatches a retrain today (#163, ADR-037 decision 5).

Reads the decision #170 writes (monitoring/decisions/latest.json, retrain-decision/v1), the latest data
manifest (manifests/latest.json) and the recent runs of model.yml on main as `gh run list --json` prints them, and
writes a plan: dispatch or not, and why. The workflow does the dispatch and the Slack message from the
plan, so this module makes no call.

The rule, in order:

1. **A person's reason** (the workflow's `retrain_reason` input) forces a retrain: one dispatch, whatever
   the decision, a run in progress or a cooldown says.
2. **No decision file**, or one dated another day than today (Boston): no dispatch. A stale `latest.json`
   (the decide step did not run, or failed) is never acted on again.
3. **The decision says no retrain:** no dispatch, the quiet day.
4. **This decision was already dispatched** (a rerun of the same day): no dispatch, forced or not. A
   dispatched run's name carries its decision's date, `Model: retrain, decision <date>: <reasons>`. A run
   that succeeded, failed or has not finished counts; a cancelled one does not, since it never ran (a
   pending dispatch that a later push to main replaced in model.yml's concurrency group). A name whose
   date does not parse is not a decision's run and is skipped.
5. Unless the decision is `forced`: **a model.yml run in progress** on main, or **a cooldown**: the
   newest earlier decision that was dispatched has `cooldown_until` after today. A decision's own
   `cooldown_until` is the cooldown its retrain opens, so it never blocks itself. Only the dispatches
   step 4 counts open one (docs/contracts/retrain-decision.md).
6. Otherwise one dispatch, with the reason `decision <date>: <reasons>` and the manifest URI.

Exit codes: 0 the plan was written (dispatch or not), 2 it could not be made (a contract file that does not
match its schema, a replay decision in the live folder, a bad argument).
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import date
from pathlib import Path

from monitoring.contracts import (
    BUCKET_URI,
    DECISIONS_DIR,
    LATEST_DECISION,
    LATEST_MANIFEST,
    ContractError,
    read,
)

TITLE_PREFIX = "Model: retrain, "
DECISION_TITLE = re.compile(r"^Model: retrain, decision (\d{4}-\d{2}-\d{2}):")
# gh run list statuses of a run that has not finished.
ACTIVE = {"queued", "in_progress", "waiting", "requested", "pending"}
# The gh run list conclusion of a run that never ran: it is not a dispatch.
CANCELLED = "cancelled"
REASON_MAX = 200


class PlanError(ValueError):
    pass


def parse_date(text: str, what: str) -> date:
    try:
        return date.fromisoformat(text)
    except (TypeError, ValueError) as exc:
        raise PlanError(f"{what} is not a YYYY-MM-DD date: {text!r}") from exc


def check_reason(text: str) -> str:
    """A person's reason: one line of printable text, at most REASON_MAX characters."""
    reason = " ".join(text.split())
    if len(reason) > REASON_MAX:
        raise PlanError(f"the reason is {len(reason)} characters; at most {REASON_MAX}")
    if any(not ch.isprintable() for ch in reason):
        raise PlanError("the reason has a control character")
    return reason


def dispatched_dates(runs: list[dict]) -> set[date]:
    """The decision dates model.yml was already dispatched for, from the run names. A cancelled run is not a
    dispatch, and a name whose date does not parse (a hand-dispatched reason) is not a decision's run."""
    dates = set()
    for run in runs:
        if run.get("event") != "workflow_dispatch":
            continue
        if str(run.get("conclusion") or "").lower() == CANCELLED:
            continue
        match = DECISION_TITLE.match(str(run.get("displayTitle", "")))
        if not match:
            continue
        try:
            dates.add(date.fromisoformat(match.group(1)))
        except ValueError:
            continue
    return dates


def active_runs(runs: list[dict]) -> list[dict]:
    return [run for run in runs if str(run.get("status", "")).lower() in ACTIVE]


def manifest_uri(bucket: Path) -> str:
    manifest = read(bucket / LATEST_MANIFEST, "manifest")
    return f"{BUCKET_URI}/manifests/{manifest['as_of']}.json" if manifest else ""


def cooldown_until(bucket: Path, today: date, dispatched: set[date]) -> date | None:
    """The cooldown the newest earlier dispatched decision opened, when it runs past today."""
    for day in sorted((d for d in dispatched if d < today), reverse=True):
        decision = read(bucket / DECISIONS_DIR / f"{day.isoformat()}.json", "decision")
        if decision is None:
            continue  # that day's file is gone; look further back
        until = decision.get("cooldown_until")
        if until and parse_date(until, "cooldown_until") > today:
            return parse_date(until, "cooldown_until")
        return None
    return None


def plan(bucket: Path, today: date, runs: list[dict], manual_reason: str = "") -> dict:
    bucket = Path(bucket)
    result = {"dispatch": False, "forced": False, "reason": None, "title": None, "manifest": None,
              "decision_date": None, "why": ""}

    def no(why: str) -> dict:
        result["why"] = why
        return result

    def yes(reason: str, forced: bool, why: str) -> dict:
        result.update(dispatch=True, forced=forced, reason=reason, title=TITLE_PREFIX + reason,
                      manifest=manifest_uri(bucket), why=why)
        return result

    manual = check_reason(manual_reason)
    if manual:
        return yes(f"manual {today.isoformat()}: {manual}", True,
                   "a person forced a retrain with a reason")

    decision = read(bucket / LATEST_DECISION, "decision")
    if decision is None:
        return no(f"no decision file ({LATEST_DECISION}): nothing to act on")
    if decision["source"] not in ("live", "manual"):
        raise ContractError(f"{LATEST_DECISION} has source {decision['source']!r}: only live or manual "
                            "decisions belong in the live folder (retrain-decision.md)")
    decided = parse_date(decision["date"], "the decision's date")
    result["decision_date"] = decided.isoformat()
    if decided != today:
        return no(f"the decision is for {decided}, not today ({today}): a stale decision is never acted on")
    if not decision["retrain"]:
        return no("the decision says no retrain")

    dispatched = dispatched_dates(runs)
    if decided in dispatched:
        return no(f"this decision ({decided}) was already dispatched: at most one triggered retrain a day")
    forced = bool(decision["forced"])
    if not forced:
        active = active_runs(runs)
        if active:
            return no(f"a model.yml run is in progress ({active[0].get('url', 'no url')}): retry tomorrow, "
                      "or force it with a reason")
        until = cooldown_until(bucket, today, dispatched)
        if until:
            return no(f"inside the cooldown of an earlier retrain until {until}")
    reason = f"decision {decided.isoformat()}: {', '.join(decision['reasons'])}"
    return yes(reason, forced, "the decision is forced" if forced else "the decision says retrain")


def load_runs(path: Path) -> list[dict]:
    try:
        runs = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise PlanError(f"{path}: not readable JSON ({exc})") from exc
    if not isinstance(runs, list) or not all(isinstance(run, dict) for run in runs):
        raise PlanError(f"{path}: not a JSON list of runs (gh run list --json)")
    return runs


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Decide whether to dispatch a retrain today (#163).")
    parser.add_argument("--bucket", required=True, help="local copy of the data bucket's layout")
    parser.add_argument("--today", required=True, help="today's Boston date, YYYY-MM-DD")
    parser.add_argument("--runs", required=True, help="model.yml's recent runs on main, from gh run list --json")
    parser.add_argument("--reason", default="", help="a person's reason: forces one retrain")
    parser.add_argument("--out", required=True, help="where to write the plan JSON")
    args = parser.parse_args(argv)
    try:
        today = parse_date(args.today, "--today")
        result = plan(Path(args.bucket), today, load_runs(Path(args.runs)), args.reason)
    except (PlanError, ContractError) as exc:
        print(f"dispatch plan failed: {exc}", file=sys.stderr)
        return 2
    Path(args.out).write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    verdict = f"dispatch ({result['reason']})" if result["dispatch"] else "no dispatch"
    print(f"{verdict}: {result['why']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
