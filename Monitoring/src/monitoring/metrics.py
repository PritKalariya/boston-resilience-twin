"""The Cloud Monitoring points of one monitor run (#169, docs/contracts/metric-names.md).

Builds the body of projects.timeSeries.create for project 1 from:
- monitoring/<date>.json, when the run wrote one: f1, precision, recall and positives per window,
  fairness_gap, group_fpr per group, fpr_gap and drift_share;
- the newest forecast file: forecast_freshness_hours, the hours from its issued_at_utc to the run's time.
  It is written on every run that has a forecast file, so a missed evening shows as a larger value;
- monitoring/decisions/<date>.json, when #170 wrote today's decision: retrain_decision, 1 or 0, labeled with
  the decision's source.

With --freshness-only (the workflow passes it when a step before this one failed) only
forecast_freshness_hours is built: a failed grade or drift must not hide a missed evening, and the other
points would come from a run that did not finish (ADR-045 decision 7).

The names, value types and label values come from the contract's metric-names.json, and a label value
outside its allowed list is an error. A null metric writes no point. Every point is a gauge at the run's
time, on the `global` resource of project 1. The runner posts the body (monitor.yml); this module never
calls the network.

Writes `timeseries.json`: `{"timeSeries": [...]}`, empty when there is nothing to write. Exit codes: 0, or 2.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import date, datetime, timezone
from pathlib import Path

from monitoring import data
from monitoring.contracts import DECISIONS_DIR, MONITORING_DIR, ContractError, read, repo_file

PROJECT_1 = "boston-resilience-twin"


def descriptors() -> tuple[str, dict[str, dict]]:
    names = json.loads(repo_file("metric-names.json").read_text(encoding="utf-8"))
    return names["prefix"], {m["name"]: m for m in names["metrics"]}


def values(output: dict | None, freshness: float | None, decision: dict | None) -> list[tuple[str, dict, float | int]]:
    """(metric, labels, value) for every point to write; nulls are left out."""
    out = []
    if output is not None:
        for window in ("7d", "30d"):
            block = output["windows"][window]
            out.append(("positives", {"window": window}, block["positives"]))
            for name in ("f1", "precision", "recall"):
                out.append((name, {"window": window}, block[name]["value"]))
        fairness = output["fairness"]
        out.append(("fairness_gap", {}, fairness["gap"]["value"]))
        for group in data.GROUPS:
            out.append(("group_fpr", {"group": group}, fairness["groups"][group]["fpr"]["value"]))
        out.append(("fpr_gap", {}, fairness["fpr_gap"]["value"]))
        out.append(("drift_share", {}, output["drift"]["share"]["value"]))
    if freshness is not None:
        out.append(("forecast_freshness_hours", {}, freshness))
    if decision is not None:
        out.append(("retrain_decision", {"source": decision["source"]}, 1 if decision["retrain"] else 0))
    return [(name, labels, value) for name, labels, value in out if value is not None]


def time_series(points: list[tuple[str, dict, float | int]], now: datetime, project: str = PROJECT_1) -> list[dict]:
    prefix, known = descriptors()
    end = now.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    series = []
    for name, labels, value in points:
        descriptor = known.get(name)
        if descriptor is None:
            raise ContractError(f"{name} is not a metric of metric-names.json")
        allowed = {label["key"]: label["allowed_values"] for label in descriptor["labels"]}
        if set(labels) != set(allowed):
            raise ContractError(f"{name} takes the labels {sorted(allowed)}, not {sorted(labels)}")
        for key, label_value in labels.items():
            if label_value not in allowed[key]:
                raise ContractError(f"{name}: {key}={label_value!r} is not one of {allowed[key]}")
        typed = {"doubleValue": float(value)} if descriptor["value_type"] == "DOUBLE" else {"int64Value": str(int(value))}
        series.append({"metric": {"type": prefix + name, "labels": labels},
                       "resource": {"type": "global", "labels": {"project_id": project}},
                       "metricKind": descriptor["metric_kind"], "valueType": descriptor["value_type"],
                       "points": [{"interval": {"endTime": end}, "value": typed}]})
    return series


def freshness_hours(bucket: Path, now: datetime) -> float | None:
    """Hours from the newest forecast file's issued_at_utc to now; None before the first forecast file."""
    paths = data.forecast_paths(bucket)
    if not paths:
        return None
    issued = data.read_forecast(paths[max(paths)])["issued_at_utc"].iloc[0].to_pydatetime()
    return round((now - issued).total_seconds() / 3600, 2)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build the Cloud Monitoring points of a monitor run (#169).")
    parser.add_argument("--bucket", required=True, help="local copy of the data bucket's layout")
    parser.add_argument("--today", required=True, help="today's Boston date, YYYY-MM-DD")
    parser.add_argument("--now", required=True, help="the run's time, UTC, YYYY-MM-DDTHH:MM:SSZ")
    parser.add_argument("--work", required=True, help="the folder with monitoring/<date>.json, if written")
    parser.add_argument("--out", required=True, help="the timeseries.json to write")
    parser.add_argument("--freshness-only", action="store_true",
                        help="build forecast_freshness_hours only (a step before this one failed)")
    args = parser.parse_args(argv)
    try:
        today = date.fromisoformat(args.today)
        now = datetime.strptime(args.now, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
        output, decision = None, None
        if not args.freshness_only:
            output = read(Path(args.work) / MONITORING_DIR / f"{today.isoformat()}.json", "monitoring")
            decision = read(Path(args.bucket) / DECISIONS_DIR / f"{today.isoformat()}.json", "decision")
        points = values(output, freshness_hours(Path(args.bucket), now), decision)
        body = {"timeSeries": time_series(points, now)}
        Path(args.out).write_text(json.dumps(body, indent=2) + "\n", encoding="utf-8")
    except (ValueError, OSError, KeyError, ContractError) as exc:
        print(f"metrics failed: {exc}", file=sys.stderr)
        return 2
    names = ", ".join(f"{s['metric']['type'].rsplit('/', 1)[1]}{s['metric']['labels'] or ''}" for s in body["timeSeries"])
    only = " (freshness only: a step before this one failed)" if args.freshness_only else ""
    print(f"metrics: {len(body['timeSeries'])} points{only}{': ' + names if names else ' (nothing to write yet)'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
