"""Grade the stored forecasts against final labels (#169): the windows and fairness blocks of
monitoring/<date>.json (docs/contracts/monitoring-output.md) and the graded rows.

1. The labels are the latest manifest's labels file (`files.labels`, checked against its md5). A label is
   final through the manifest's `last_final_label_date` L, so `end` = min(L, today - 2 days): the contract's
   newest forecast date whose labels are final.
2. Every stored forecast with a forecast date at or before `end` is joined to its label by unit and date.
   A row is graded only when the labels hold that neighborhood-day; each forecast is graded at its own
   threshold, the `prediction` it was issued with. The join never reads a data version: a model's training
   data version can equal a forecast's live one (a retrain on a manifest), and nothing here compares them.
   Each forecast has its `data_version` checked against its evening's manifest, `manifests/<as_of>.json`,
   when the bucket has it: "sha256:" + the sha256 of the stored bytes (data.data_version), as the forecast
   contract says and as the model workflow computes it. A mismatch means that evening was rerun and the rerun
   did not rewrite the forecast (data-manifest.md, "A rerun for the same `as_of`"). That forecast is skipped,
   listed in `skipped_forecasts` and warned about, and the rest are graded: by the time a forecast is due its
   evening can no longer be rerun, so failing would stop the monitor until it left the window.
3. The 7- and 30-day windows end on `end`. Each counts positives, tp, fp and fn; F1, precision and recall
   are null with "insufficient data" under 5 positives and null with "undefined" on a zero denominator.
4. Fairness is over the 30-day window, per poverty group (poverty_groups.csv; Harbor Islands is ungrouped):
   positives, recall, fp, negatives and the false-positive rate, counted with Fairlearn's MetricFrame
   (ADR-008), and the two gaps. Under 5 positives a recall is null, under 5 negatives a rate is null, and a
   gap with a null side is null.
5. `model_version` and `data_version` are the newest graded forecast's; with nothing graded yet, the newest
   stored forecast's.

Writes `grade.json` (the blocks above, and the counts behind them) and `graded/<forecast_date>.parquet`, one
file per graded forecast date: the forecast's columns, `label`, `outcome` (tp, fp, fn or tn), and the
manifest the labels came from. With no manifest or no forecast yet it writes `grade.json` with `skipped`.

Exit codes: 0, or 2 on a file that breaks its contract or a failed check.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import date, timedelta
from pathlib import Path

import pandas as pd

from monitoring import data
from monitoring.contracts import LATEST_MANIFEST, MANIFESTS_DIR, ContractError, read

WINDOWS = {"7d": 7, "30d": 30}
MIN_COUNT = 5  # the contract's 5-positive (and 5-negative) rule
FINAL_AFTER_DAYS = 2  # end <= date - 2 days
INSUFFICIENT, UNDEFINED = "insufficient data", "undefined"


def metric(value: float | None, reason: str | None = None) -> dict:
    """A contract metric object; a ratio is rounded to 4 decimals, as the fixtures are."""
    if value is None:
        return {"value": None, "reason": reason}
    return {"value": round(float(value), 4), "reason": None}


def ratio(numerator: int, denominator: int, enough: bool) -> dict:
    if not enough:
        return metric(None, INSUFFICIENT)
    if denominator == 0:
        return metric(None, UNDEFINED)
    return metric(numerator / denominator)


def counts(rows: pd.DataFrame) -> dict:
    flagged, surge = rows["prediction"] == 1, rows["label"] == 1
    return {"tp": int((flagged & surge).sum()), "fp": int((flagged & ~surge).sum()),
            "fn": int((~flagged & surge).sum()), "tn": int((~flagged & ~surge).sum())}


def window_block(rows: pd.DataFrame, start: date, end: date) -> dict:
    c = counts(rows)
    positives = c["tp"] + c["fn"]
    enough = positives >= MIN_COUNT
    return {"start": start.isoformat(), "end": end.isoformat(), "positives": positives,
            "tp": c["tp"], "fp": c["fp"], "fn": c["fn"],
            "f1": ratio(2 * c["tp"], 2 * c["tp"] + c["fp"] + c["fn"], enough),
            "precision": ratio(c["tp"], c["tp"] + c["fp"], enough),
            "recall": ratio(c["tp"], positives, enough)}


def group_counts(rows: pd.DataFrame, groups: dict[str, str]) -> dict[str, dict]:
    """Each poverty group's 30-day positives, tp, fp and negatives, from Fairlearn's MetricFrame. A group with
    no graded row gets zeros."""
    from fairlearn.metrics import MetricFrame

    zero = {"positives": 0, "tp": 0, "fp": 0, "negatives": 0}
    out = {group: dict(zero) for group in data.GROUPS}
    unknown = sorted(set(rows["unit"]) - set(groups))
    if unknown:
        raise ContractError(f"units with no poverty group row: {unknown}")
    if rows.empty:
        return out
    frame = MetricFrame(
        metrics={
            "positives": lambda y, p: int((y == 1).sum()),
            "tp": lambda y, p: int(((y == 1) & (p == 1)).sum()),
            "fp": lambda y, p: int(((y == 0) & (p == 1)).sum()),
            "negatives": lambda y, p: int((y == 0).sum()),
        },
        y_true=rows["label"].to_numpy(), y_pred=rows["prediction"].to_numpy(),
        sensitive_features=rows["unit"].map(groups).rename("group").to_numpy())
    for group, values in frame.by_group.iterrows():
        if group in out:
            out[group] = {name: int(values[name]) for name in zero}
    return out


def fairness_block(rows: pd.DataFrame, groups: dict[str, str]) -> dict:
    blocks, raw = {}, {}
    for group, c in group_counts(rows, groups).items():
        recall_enough, fpr_enough = c["positives"] >= MIN_COUNT, c["negatives"] >= MIN_COUNT
        raw[group] = (c["tp"] / c["positives"] if recall_enough else None,
                      c["fp"] / c["negatives"] if fpr_enough else None)
        blocks[group] = {"positives": c["positives"], "recall": ratio(c["tp"], c["positives"], recall_enough),
                         "fp": c["fp"], "negatives": c["negatives"],
                         "fpr": ratio(c["fp"], c["negatives"], fpr_enough)}

    def gap(index: int) -> dict:
        lower, higher = raw["lower"][index], raw["higher"][index]
        if lower is None or higher is None:
            return metric(None, INSUFFICIENT)
        return metric(abs(lower - higher))  # from the unrounded rates, then rounded

    return {"groups": {g: blocks[g] for g in ("higher", "lower")}, "gap": gap(0), "fpr_gap": gap(1)}


def grade(bucket: Path, today: date) -> tuple[dict, dict[date, pd.DataFrame]]:
    """grade.json's content and the graded rows by forecast date."""
    manifest = read(Path(bucket) / LATEST_MANIFEST, "manifest")
    if manifest is None:
        return {"skipped": "no manifest in the bucket yet, so no final labels to grade against"}, {}
    paths = data.forecast_paths(bucket)
    if not paths:
        return {"skipped": "no forecast file in the bucket yet"}, {}

    final_through = date.fromisoformat(manifest["last_final_label_date"])
    end = min(final_through, today - timedelta(days=FINAL_AFTER_DAYS))
    due, skipped = [], []
    for frame in (data.read_forecast(path) for day, path in paths.items() if day <= end):
        mismatch = data_version_mismatch(bucket, frame)
        if mismatch:
            skipped.append(mismatch)
        else:
            due.append(frame)
    rows = pd.concat(due, ignore_index=True) if due else data.read_forecast(paths[max(paths)]).iloc[0:0]
    graded = join_labels(rows, data.read_labels(bucket, manifest))
    graded["labels_manifest"] = manifest["as_of"]

    windows = {}
    for name, days in WINDOWS.items():  # graded holds no date after end, so each window is start to end
        start = end - timedelta(days=days - 1)
        windows[name] = window_block(graded[graded["forecast_date"] >= start], start, end)
    last30 = graded[graded["forecast_date"] >= end - timedelta(days=WINDOWS["30d"] - 1)]

    # The version graded: the newest graded forecast's, or with none graded yet the newest stored one's.
    source = graded[graded["forecast_date"] == graded["forecast_date"].max()] if len(graded) \
        else data.read_forecast(paths[max(paths)])
    content = {
        "model_version": str(source["model_version"].iloc[0]),
        "data_version": str(source["data_version"].iloc[0]),
        "windows": windows,
        "fairness": fairness_block(last30, data.poverty_groups()),
        "graded": {"labels_manifest": manifest["as_of"], "last_final_label_date": manifest["last_final_label_date"],
                   "forecast_dates": int(graded["forecast_date"].nunique()), "rows": len(graded),
                   "rows_without_a_label": len(rows) - len(graded), "skipped_forecasts": skipped},
    }
    by_date = {day: frame.reset_index(drop=True) for day, frame in graded.groupby("forecast_date")}
    return content, by_date


def data_version_mismatch(bucket: Path, forecast: pd.DataFrame) -> dict | None:
    """None when a forecast's data_version is the live data version of its evening's manifest, or that file is
    not in the bucket (forecast-file.md); otherwise what differs."""
    as_of = forecast["as_of"].iloc[0]
    path = Path(bucket) / MANIFESTS_DIR / f"{as_of.isoformat()}.json"
    if not path.is_file():
        return None
    carried, computed = str(forecast["data_version"].iloc[0]), data.data_version(path)
    if carried == computed:
        return None
    return {"forecast_date": forecast["forecast_date"].iloc[0].isoformat(), "as_of": as_of.isoformat(),
            "data_version": carried, "manifest_data_version": computed}


def join_labels(rows: pd.DataFrame, labels: pd.DataFrame) -> pd.DataFrame:
    """The forecast rows that have a label, with `label` and `outcome` added."""
    graded = rows.merge(labels, left_on=["unit", "forecast_date"], right_on=["unit", "date"], how="inner")
    graded = graded.drop(columns="date")
    flagged, surge = graded["prediction"] == 1, graded["label"] == 1
    graded["outcome"] = "tn"
    graded.loc[flagged & surge, "outcome"] = "tp"
    graded.loc[flagged & ~surge, "outcome"] = "fp"
    graded.loc[~flagged & surge, "outcome"] = "fn"
    return graded


def write(out_dir: Path, content: dict, by_date: dict[date, pd.DataFrame]) -> None:
    out_dir = Path(out_dir)
    (out_dir / "graded").mkdir(parents=True, exist_ok=True)
    for day, frame in by_date.items():
        frame.to_parquet(out_dir / "graded" / f"{day.isoformat()}.parquet", index=False)
    (out_dir / "grade.json").write_text(json.dumps(content, indent=2) + "\n", encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Grade the stored forecasts against final labels (#169).")
    parser.add_argument("--bucket", required=True, help="local copy of the data bucket's layout")
    parser.add_argument("--today", required=True, help="today's Boston date, YYYY-MM-DD")
    parser.add_argument("--out", required=True, help="folder for grade.json and graded/")
    args = parser.parse_args(argv)
    try:
        content, by_date = grade(Path(args.bucket), date.fromisoformat(args.today))
        write(Path(args.out), content, by_date)
    except (ValueError, OSError, KeyError, ContractError) as exc:
        print(f"grade failed: {exc}", file=sys.stderr)
        return 2
    if "skipped" in content:
        print(f"grade: {content['skipped']}; graded nothing")
        return 0
    for s in content["graded"]["skipped_forecasts"]:
        print(f"::warning::skipped the forecast for {s['forecast_date']}: it carries data_version {s['data_version']}, "
              f"but manifests/{s['as_of']}.json is {s['manifest_data_version']}, so the evening of {s['as_of']} was "
              "rerun and the rerun did not rewrite the forecast (docs/runbook/monitoring.md, \"A forecast whose "
              "manifest was replaced\")")
    w = content["windows"]
    print(f"grade: {content['graded']['rows']} rows graded, labels final to {content['graded']['last_final_label_date']}; "
          f"7d {w['7d']['start']} to {w['7d']['end']}: {w['7d']['positives']} positives, "
          f"30d: {w['30d']['positives']} positives")
    return 0


if __name__ == "__main__":
    sys.exit(main())
