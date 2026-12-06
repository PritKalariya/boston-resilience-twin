"""The decide step of the monitor workflow, as a stub (#163).

#170 replaces `decide` (it will write monitoring/decisions/<date>.json and latest.json, retrain-decision/v1).
Until then the stub reads today's monitoring output, which the run wrote just before it (#169), and the latest
decision from a local copy of the bucket, checks them against their schemas and says what its replacement
will do. It writes nothing, so the workflow never puts a made-up decision in the bucket. #169 replaced the
grade and drift stubs with monitoring.grade and monitoring.drift.

Exit codes: 0, or 2 when a contract file exists but does not match its schema.
"""

from __future__ import annotations

import argparse
import sys
from datetime import date
from pathlib import Path

from monitoring.contracts import LATEST_DECISION, ContractError, read


def decide(bucket: Path, today: date) -> str:
    output = read(bucket / "monitoring" / f"{today.isoformat()}.json", "monitoring")
    decision = read(bucket / LATEST_DECISION, "decision")
    seen = f"monitoring output {output['date']}" if output else "no monitoring output for today"
    latest = f"latest decision {decision['date']}" if decision else "no decision file yet"
    return (f"decide stub (#170 replaces it): {seen}, {latest}; will write "
            f"monitoring/decisions/{today.isoformat()}.json and latest.json; writes nothing")


STEPS = {"decide": decide}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="The monitor workflow's stub step (#163).")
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
