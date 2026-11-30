"""The grade, drift and decide steps of the monitor workflow, as stubs (#163).

#169 replaces `grade` and `drift` (they will write monitoring/<date>.json, monitoring-output/v1) and #170
replaces `decide` (it will write monitoring/decisions/<date>.json and latest.json, retrain-decision/v1).
Until then each stub reads only D5's contract files from a local copy of the bucket, checks them against
their schemas and says what its replacement will do. A stub writes nothing, so the workflow never puts a
made-up monitoring output or decision in the bucket.

Exit codes: 0, or 2 when a contract file exists but does not match its schema.
"""

from __future__ import annotations

import argparse
import sys
from datetime import date
from pathlib import Path

from monitoring.contracts import LATEST_DECISION, LATEST_MANIFEST, ContractError, read


def grade(bucket: Path, today: date) -> str:
    manifest = read(bucket / LATEST_MANIFEST, "manifest")
    if manifest is None:
        return "grade stub (#169 replaces it): no manifest yet, nothing to grade; writes nothing"
    return (f"grade stub (#169 replaces it): manifest {manifest['as_of']}, labels final to "
            f"{manifest['last_final_label_date']}; will grade the 7- and 30-day windows into "
            f"monitoring/{today.isoformat()}.json; writes nothing")


def drift(bucket: Path, today: date) -> str:
    manifest = read(bucket / LATEST_MANIFEST, "manifest")
    if manifest is None:
        return "drift stub (#169 replaces it): no manifest yet, no forecast rows to compare; writes nothing"
    return (f"drift stub (#169 replaces it): forecast rows of {manifest['as_of']} "
            f"({manifest['files']['forecast_rows']['content_path']}); will add drift to "
            f"monitoring/{today.isoformat()}.json; writes nothing")


def decide(bucket: Path, today: date) -> str:
    output = read(bucket / "monitoring" / f"{today.isoformat()}.json", "monitoring")
    decision = read(bucket / LATEST_DECISION, "decision")
    seen = f"monitoring output {output['date']}" if output else "no monitoring output for today"
    latest = f"latest decision {decision['date']}" if decision else "no decision file yet"
    return (f"decide stub (#170 replaces it): {seen}, {latest}; will write "
            f"monitoring/decisions/{today.isoformat()}.json and latest.json; writes nothing")


STEPS = {"grade": grade, "drift": drift, "decide": decide}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="The monitor workflow's stub steps (#163).")
    parser.add_argument("step", choices=sorted(STEPS))
    parser.add_argument("--bucket", required=True, help="local copy of the data bucket's layout")
    parser.add_argument("--today", required=True, help="today's Boston date, YYYY-MM-DD")
    args = parser.parse_args(argv)
    try:
        today = date.fromisoformat(args.today)
        print(STEPS[args.step](Path(args.bucket), today))
    except (ValueError, ContractError) as exc:
        print(f"{args.step} stub failed: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
