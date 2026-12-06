"""The replay (#170): the champion scored day by day on the test window, graded with D15's code, and the rule's
decisions on each day, for calibrating the thresholds.

For each monitoring date d from --first to --last, as the monitor would have run on d:
- the 7- and 30-day windows end on d - 2 (the newest forecast date with final labels) and hold only rows from
  --first on, so no window reaches back into the validation year the threshold was chosen on. Windows and
  fairness are monitoring.grade's window_block and fairness_block.
- drift compares the 14 forecast dates ending on d + 1 (the forecast issued on d) with the same dates of each
  year from 2024 on, with monitoring.drift's functions. The current rows come from the features file, whose
  weather from 2024 on is the day-before forecast the live rows carry (ADR-003).
- the rule reads those outputs (retraining.rule) and the cooldown is applied as the dispatch rule applies it:
  a day that fires while an earlier dispatch's cooldown runs is not dispatched.

The model is a registry version's folder (model.joblib and metadata.json), checked by monitoring.model.load.
The data are the manifest's labels and features, each checked against its md5. Writes timeline.csv (one row a
day: the metrics, the drift, the reasons, whether it dispatched), replay.png and summary.json.

Exit codes: 0, or 2 on a file that breaks its contract.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import date, timedelta
from pathlib import Path
from typing import Callable

import pandas as pd

from monitoring import data, drift, grade, model
from monitoring.contracts import MANIFESTS_DIR, ContractError
from retraining import rule, thresholds

DriftFn = Callable[[date], dict]


def scored_rows(features: pd.DataFrame, labels: pd.DataFrame, served: model.Model, since: date) -> pd.DataFrame:
    """Every neighborhood-day from `since` on, with the model's probability, its prediction at the model's own
    threshold and the label (null where the labels hold none)."""
    rows = features.copy()
    rows["date"] = pd.to_datetime(rows["date"]).dt.date
    rows = rows[rows["date"] >= since].reset_index(drop=True)
    rows["probability"] = model.probabilities(served, rows)
    rows["prediction"] = (rows["probability"] >= served.threshold).astype("int8")
    return rows.merge(labels, on=["unit", "date"], how="left")


def graded_block(rows: pd.DataFrame, end: date, first: date) -> tuple[dict, dict]:
    labelled = rows[rows["label"].notna() & (rows["date"] >= first)]
    windows = {}
    for name, days in grade.WINDOWS.items():
        start = end - timedelta(days=days - 1)
        windows[name] = grade.window_block(labelled[(labelled["date"] >= start) & (labelled["date"] <= end)],
                                           start, end)
    last30 = labelled[(labelled["date"] > end - timedelta(days=30)) & (labelled["date"] <= end)]
    return windows, grade.fairness_block(last30, data.poverty_groups())


def evidently_drift(rows: pd.DataFrame) -> DriftFn:
    inputs = data.model_inputs()
    day_level = [name for name in data.day_level_inputs() if name in inputs]
    columns = ["unit", "date", *inputs, drift.PROBABILITY]

    def on(newest: date) -> dict:
        days = drift.current_dates(newest)
        current = rows[rows["date"].isin(set(days))][columns].copy()
        reference = rows[rows["date"].isin(set(drift.reference_dates(days)))][columns].copy()
        if current.empty or reference.empty:
            return {"share": grade.metric(None, drift.NO_DATA), "drifted_features": [],
                    "prediction_drift": {"detected": False, "score": None, "method": drift.NOT_RUN}}
        current = drift.one_value_per_date(current, day_level)
        reference = drift.one_value_per_date(reference, day_level)
        tested = [n for n in inputs if current[n].notna().any() and reference[n].notna().any()]
        drifted, probability = drift.read_results(drift.evidently_report(current, reference, tested, True), tested)
        return {"share": grade.metric(len(drifted) / len(inputs)), "drifted_features": drifted,
                "prediction_drift": probability or {"detected": False, "score": None, "method": drift.NOT_RUN}}

    return on


def replay(rows: pd.DataFrame, first: date, last: date, validation_f1: float, t: thresholds.Thresholds,
           drift_on: DriftFn) -> pd.DataFrame:
    outputs: dict[date, dict] = {}
    timeline = []
    cooldown_until: date | None = None
    day = first
    while day <= last:
        windows, fairness = graded_block(rows, day - timedelta(days=grade.FINAL_AFTER_DAYS), first)
        drift_block = drift_on(day + timedelta(days=1))
        outputs[day] = {"windows": windows, "fairness": fairness, "drift": drift_block}
        reasons = rule.reasons(day, outputs, validation_f1, t)
        blocked = bool(reasons) and cooldown_until is not None and cooldown_until > day
        dispatched = bool(reasons) and not blocked
        if dispatched:
            cooldown_until = day + timedelta(days=t.cooldown_days)
        w30 = windows["30d"]
        timeline.append({
            "date": day.isoformat(), "window_end": w30["end"],
            "positives_30d": w30["positives"], "f1_30d": w30["f1"]["value"], "f1_7d": windows["7d"]["f1"]["value"],
            "recall_gap": fairness["gap"]["value"],
            "positives_higher": fairness["groups"]["higher"]["positives"],
            "positives_lower": fairness["groups"]["lower"]["positives"],
            "drift_share": drift_block["share"]["value"],
            "drifted_features": " ".join(drift_block["drifted_features"]),
            "prediction_drift": drift_block["prediction_drift"]["detected"],
            "reasons": " ".join(reasons), "dispatched": dispatched, "blocked_by_cooldown": blocked})
        day += timedelta(days=1)
    return pd.DataFrame(timeline)


def plot(timeline: pd.DataFrame, floor: float, t: thresholds.Thresholds, path: Path) -> None:
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    days = pd.to_datetime(timeline["date"])
    fig, axes = plt.subplots(4, 1, figsize=(12, 10), sharex=True)
    panels = [("f1_30d", f"30-day F1 (floor {floor})", floor), ("recall_gap", "Recall gap", t.fairness_gap),
              ("drift_share", "Drift share", t.drift_share), ("positives_30d", "30-day positives", t.f1_min_positives)]
    for ax, (column, title, line) in zip(axes, panels):
        ax.plot(days, timeline[column], lw=1)
        ax.axhline(line, color="grey", ls="--", lw=1)
        ax.set_title(title, loc="left", fontsize=10)
        for when in days[timeline["dispatched"]]:
            ax.axvline(when, color="tab:red", alpha=0.4, lw=1)
    axes[-1].set_xlabel("monitoring date (red: a dispatched retrain)")
    fig.tight_layout()
    fig.savefig(path, dpi=110)
    plt.close(fig)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Replay the champion on the test window (#170).")
    parser.add_argument("--bucket", required=True, help="local copy of the bucket: the manifest and its two files")
    parser.add_argument("--manifest", required=True, help="the manifest's as_of date, YYYY-MM-DD")
    parser.add_argument("--model", required=True, help="the registry version's folder (model.joblib, metadata.json)")
    parser.add_argument("--first", default="2025-01-01")
    parser.add_argument("--last", default="2026-06-30")
    parser.add_argument("--out", required=True)
    args = parser.parse_args(argv)
    try:
        bucket, first, last = Path(args.bucket), date.fromisoformat(args.first), date.fromisoformat(args.last)
        manifest = data.manifest_of(bucket, date.fromisoformat(args.manifest))
        if manifest is None:
            raise ContractError(f"no manifest {args.manifest} in {bucket / MANIFESTS_DIR}")
        metadata = json.loads((Path(args.model) / model.METADATA_FILE).read_text(encoding="utf-8"))
        served = model.load(Path(args.model), metadata.get("mlflow_run_id"))
        validation_f1 = float(metadata["validation"]["f1"])
        t = thresholds.load()
        features = pd.read_parquet(data.manifest_file(bucket, manifest, "features"))
        rows = scored_rows(features, data.read_labels(bucket, manifest), served, date(drift.REFERENCE_FIRST_YEAR, 1, 1))
        timeline = replay(rows, first, last, validation_f1, t, evidently_drift(rows))
    except (OSError, KeyError, ValueError, ContractError) as exc:
        print(f"replay failed: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    timeline.to_csv(out / "timeline.csv", index=False)
    plot(timeline, t.f1_floor(validation_f1), t, out / "replay.png")
    fired = timeline[timeline["reasons"] != ""]
    summary = {"first": args.first, "last": args.last, "manifest": manifest["as_of"],
               "data_version": data.data_version(bucket / MANIFESTS_DIR / f"{manifest['as_of']}.json"),
               "model_sha256": metadata["files"][model.MODEL_FILE], "validation_f1": validation_f1,
               "f1_floor": t.f1_floor(validation_f1), "thresholds_sha256": t.sha256,
               "days": len(timeline), "days_fired": len(fired), "dispatched": timeline.loc[timeline["dispatched"], "date"].tolist(),
               "reasons": {name: int(fired["reasons"].str.contains(name).sum()) for name in rule.REASONS}}
    (out / "summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    print(f"replay {args.first} to {args.last}: {len(fired)} days fired, {len(summary['dispatched'])} dispatched")
    return 0


if __name__ == "__main__":
    sys.exit(main())
