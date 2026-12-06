"""The decide step of the monitor workflow (#170, replacing #163's stub): today's retrain decision.

Reads, from a local copy of the bucket, today's monitoring output and the ones before it that the drift test
needs; from the served model's folder (the fetch step's deploy.py --keep), metadata.json's validation F1; and
the thresholds file. Writes monitoring/decisions/<today>.json and latest.json (retrain-decision/v1, source
live) under --out: the dated file first, then latest.json as a copy of its bytes. The workflow uploads both.

With no monitoring output for today it writes nothing: a decision names the output it read, and the dispatch
rule never acts on a stale latest.json. With no model folder the F1 test cannot run and is skipped.

Exit codes: 0, or 2 on a contract file or thresholds file that is not valid.
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
from datetime import date, timedelta
from pathlib import Path

from monitoring.contracts import DECISIONS_DIR, MONITORING_DIR, ContractError, read, validator
from retraining import rule, thresholds


def validation_f1(model_dir: Path | None) -> float | None:
    if model_dir is None or not (Path(model_dir) / "metadata.json").is_file():
        return None
    try:
        metadata = json.loads((Path(model_dir) / "metadata.json").read_text(encoding="utf-8"))
        f1 = metadata["validation"]["f1"]
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise ContractError(f"metadata.json has no validation F1 ({type(exc).__name__}: {exc})") from None
    if isinstance(f1, bool) or not isinstance(f1, (int, float)) or not 0 <= f1 <= 1:
        raise ContractError(f"metadata.json validation F1 is {f1!r}, not a number from 0 to 1")
    return float(f1)


def outputs(bucket: Path, today: date, days: int) -> dict[date, dict]:
    found = {}
    for offset in range(days):
        day = today - timedelta(days=offset)
        output = read(Path(bucket) / MONITORING_DIR / f"{day.isoformat()}.json", "monitoring")
        if output is not None:
            found[day] = output
    return found


def write(out: Path, content: dict) -> Path:
    errors = list(validator("decision").iter_errors(content))
    if errors:
        raise ContractError(f"the decision does not match its schema: {errors[0].message}")
    folder = Path(out) / DECISIONS_DIR
    folder.mkdir(parents=True, exist_ok=True)
    dated = folder / f"{content['date']}.json"
    dated.write_text(json.dumps(content, indent=2) + "\n", encoding="utf-8")
    shutil.copyfile(dated, folder / "latest.json")
    return dated


def decide(bucket: Path, today: date, model_dir: Path | None, out: Path, t: thresholds.Thresholds) -> str:
    found = outputs(bucket, today, t.drift_days)
    if today not in found:
        return f"no monitoring output for {today}: no decision written"
    f1 = validation_f1(model_dir)
    reasons = rule.reasons(today, found, f1, t)
    path = write(out, rule.decision(today, reasons, t))
    floor = f"F1 floor {t.f1_floor(f1)}" if f1 is not None else "no model folder, so no F1 test"
    said = f"retrain: {', '.join(reasons)}" if reasons else "no retrain"
    return f"decision {today}: {said} ({floor}; thresholds {t.sha256[:12]}); wrote {path.name} and latest.json"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Today's retrain decision (#170).")
    parser.add_argument("--bucket", required=True, help="local copy of the data bucket's layout")
    parser.add_argument("--today", required=True, help="today's Boston date, YYYY-MM-DD")
    parser.add_argument("--model", help="the served model's folder (metadata.json); absent before any forecast")
    parser.add_argument("--out", required=True, help="where monitoring/decisions/ is written")
    args = parser.parse_args(argv)
    try:
        today = date.fromisoformat(args.today)
        print(decide(Path(args.bucket), today, Path(args.model) if args.model else None, Path(args.out),
                     thresholds.load()))
    except (FileNotFoundError, ValueError, ContractError) as exc:
        print(f"decide failed: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
