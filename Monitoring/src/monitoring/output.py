"""Write monitoring/<date>.json (#169, docs/contracts/monitoring-output.md) from grade.json and drift.json.

It takes only the contract's fields from each, checks the file against monitoring-output.schema.json and the
contract's cross-field rules, and writes `monitoring/<date>.json` in the output folder. When either step
skipped (no manifest or no forecast yet), it writes nothing and says why: there is no forecast whose
model_version and data_version the file could name.

Exit codes: 0, or 2 when an input is missing or the file would break its contract.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import date, timedelta
from pathlib import Path

from monitoring.contracts import MONITORING_DIR, ContractError, validator

CONTRACT = "monitoring/v1"


def check_rules(content: dict) -> None:
    """The contract's rules a schema cannot say."""
    windows = content["windows"]
    if windows["7d"]["end"] != windows["30d"]["end"]:
        raise ContractError("the two windows do not share their end")
    if date.fromisoformat(windows["30d"]["end"]) > date.fromisoformat(content["date"]) - timedelta(days=2):
        raise ContractError("end is later than date - 2 days")
    for name, block in windows.items():
        if block["positives"] != block["tp"] + block["fn"]:
            raise ContractError(f"window {name}: positives is not tp + fn")
    if windows["30d"]["positives"] < windows["7d"]["positives"]:
        raise ContractError("the 30-day window has fewer positives than the 7-day one")
    groups = content["fairness"]["groups"]
    if sum(g["positives"] for g in groups.values()) > windows["30d"]["positives"]:
        raise ContractError("the groups' positives exceed the 30-day window's")
    if sum(g["fp"] for g in groups.values()) > windows["30d"]["fp"]:
        raise ContractError("the groups' false positives exceed the 30-day window's")
    if any(g["fp"] > g["negatives"] for g in groups.values()):
        raise ContractError("a group has more false positives than negatives")


def build(today: date, grade: dict, drift: dict) -> dict:
    content = {
        "contract": CONTRACT,
        "date": today.isoformat(),
        "model_version": grade["model_version"],
        "data_version": grade["data_version"],
        "windows": grade["windows"],
        "fairness": grade["fairness"],
        "drift": {key: drift[key] for key in ("share", "drifted_features", "prediction_drift")},
    }
    errors = sorted(validator("monitoring").iter_errors(content), key=lambda e: list(e.absolute_path))
    if errors:
        where = "/".join(str(part) for part in errors[0].absolute_path) or "(top level)"
        raise ContractError(f"the monitoring output breaks its schema at {where}: {errors[0].message}")
    check_rules(content)
    return content


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Write monitoring/<date>.json from grade.json and drift.json (#169).")
    parser.add_argument("--today", required=True, help="today's Boston date, YYYY-MM-DD")
    parser.add_argument("--work", required=True, help="the folder grade.json and drift.json are in; the file is "
                                                      "written to its monitoring/ subfolder")
    args = parser.parse_args(argv)
    work = Path(args.work)
    try:
        today = date.fromisoformat(args.today)
        grade = json.loads((work / "grade.json").read_text(encoding="utf-8"))
        drift = json.loads((work / "drift.json").read_text(encoding="utf-8"))
        skipped = grade.get("skipped") or drift.get("skipped")
        if skipped:
            print(f"monitoring output: none written ({skipped})")
            return 0
        content = build(today, grade, drift)
        target = work / MONITORING_DIR / f"{today.isoformat()}.json"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(content, indent=2) + "\n", encoding="utf-8")
    except (ValueError, OSError, KeyError, ContractError) as exc:
        print(f"monitoring output failed: {exc}", file=sys.stderr)
        return 2
    print(f"monitoring output: {target} (model version {content['model_version']}, "
          f"windows end {content['windows']['30d']['end']})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
