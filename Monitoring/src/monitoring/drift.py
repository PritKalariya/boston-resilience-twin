"""Drift with Evidently (#169): the drift block of monitoring/<date>.json and the HTML report.

The current rows are the last 14 forecast dates, ending on the newest stored forecast: for each date d, the
forecast rows file the manifest of d - 1 names (`files.forecast_rows`, the rows sent to /predict, checked
against its md5), with the probability its forecast file carries.

The reference rows are the same calendar dates of each earlier year from 2024 on, from the latest manifest's
features file. 2024 is the first year whose weather inputs are the day-before forecast (ADR-003), as the live
rows' are, so a change of weather source does not read as drift (ADR-044 decision 4). February 29 has no date
in a year that lacks one and is left out of that year.

The reference probabilities are the served model's (monitoring.model): the version that issued the newest
forecast, scoring the reference rows offline. A reference day inside that version's train window
(metadata.json windows.train) is left out of the probability test, since a model is sharper on the rows it
was fitted on; the feature test keeps every reference day (ADR-044 decision 5).

One Evidently report holds both tests, with Evidently's default test and threshold for each column (by its
type and the number of values):
- the data drift over the catalog's model inputs. An input of a day-level group (data.DAY_LEVEL_GROUPS: the
  calendar, the alerts, the weather and the tide) has one value per day for all 24 neighborhoods, so it is
  tested on one value per date, in the current and the reference rows alike: the other 23 copies are blanked,
  and Evidently drops a missing value before it picks its test. Tested as 24 copies, ordinary weather would
  read as drift on most days. A column counts as drifted when Evidently's test for it fails. A column with no
  value in the current or the reference rows cannot be tested and is not counted; the report names it.
  drift.share = drifted columns / all model inputs (the contract's denominator).
- the drift of the predicted probability, one value per neighborhood-day.

With no current or no reference rows, share is null with "no data", no feature drifted, and the prediction
test did not run (score null). With no reference day after the train window, or no current probability, the
prediction test does not run either. Any Evidently error fails the step (the contract: a tool error is a
workflow failure, not a null).

Writes `drift.json` (the block, and what it was computed on) and `drift.html` (Evidently's report).
With no manifest or no forecast yet it writes `drift.json` with `skipped`. Exit codes: 0, or 2.
"""

from __future__ import annotations

import argparse
import json
import sys
import warnings
from datetime import date, timedelta
from pathlib import Path

import pandas as pd

from monitoring import data, model
from monitoring.contracts import LATEST_MANIFEST, ContractError, read
from monitoring.grade import metric

DRIFT_DAYS = 14
REFERENCE_FIRST_YEAR = 2024  # the first year of day-before forecast weather (ADR-003)
PROBABILITY = "probability"
NOT_RUN = "not run"
NO_DATA = "no data"


def current_dates(newest: date) -> list[date]:
    return [newest - timedelta(days=offset) for offset in range(DRIFT_DAYS - 1, -1, -1)]


def reference_dates(days: list[date], first_year: int = REFERENCE_FIRST_YEAR) -> list[date]:
    """The same calendar date of each year from first_year up to the year before the date's own."""
    out = set()
    for day in days:
        for year in range(first_year, day.year):
            try:
                out.add(day.replace(year=year))
            except ValueError:  # February 29 in a year without one
                continue
    return sorted(out)


def current_rows(bucket: Path, days: list[date], inputs: list[str]) -> tuple[pd.DataFrame, list[str]]:
    """The forecast rows of each date whose evening wrote a manifest, with the forecast's probability (null
    when that evening wrote no forecast file); and the dates that had no rows."""
    forecasts = data.forecast_paths(bucket)
    frames, missing = [], []
    for day in days:
        manifest = data.manifest_of(bucket, day - timedelta(days=1))
        if manifest is None:
            missing.append(day.isoformat())
            continue
        rows = pd.read_parquet(data.manifest_file(bucket, manifest, "forecast_rows"))
        absent = [name for name in inputs if name not in rows.columns]
        if absent:
            raise ContractError(f"the forecast rows of {manifest['as_of']} lack the model inputs {absent}")
        rows = rows[["unit", *inputs]].copy()
        if day in forecasts:
            issued = data.read_forecast(forecasts[day])[["unit", PROBABILITY]]
            rows = rows.merge(issued, on="unit", how="left")
        else:
            rows[PROBABILITY] = float("nan")
        rows["date"] = day
        frames.append(rows)
    frame = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame(columns=["unit", "date", *inputs, PROBABILITY])
    return frame, missing


def reference_rows(bucket: Path, manifest: dict, dates: list[date], inputs: list[str]) -> pd.DataFrame:
    features = pd.read_parquet(data.manifest_file(bucket, manifest, "features"))
    absent = [name for name in inputs if name not in features.columns]
    if absent:
        raise ContractError(f"the features file of the manifest of {manifest['as_of']} lacks the model inputs {absent}")
    features["date"] = pd.to_datetime(features["date"]).dt.date
    return features[features["date"].isin(set(dates))].reset_index(drop=True)


def one_value_per_date(frame: pd.DataFrame, columns: list[str]) -> pd.DataFrame:
    """The frame with each day-level column kept on one row per date (its first value that day) and blanked
    on the others, so Evidently tests one value per day. Rows and the other columns are unchanged."""
    frame = frame.sort_values(["date", "unit"]).reset_index(drop=True)
    if not columns or frame.empty:
        return frame
    first = frame.groupby("date")[columns].transform("first")  # the day's first non-null value
    copies = frame["date"].duplicated()
    frame[columns] = first.astype("float64").mask(copies)
    return frame


def evidently_report(current: pd.DataFrame, reference: pd.DataFrame, columns: list[str], with_probability: bool):
    """Evidently's snapshot of the data drift over columns and, when with_probability, the probability's drift."""
    from evidently import DataDefinition, Dataset, Report
    from evidently.metrics import ValueDrift
    from evidently.presets import DataDriftPreset

    numeric = columns + ([PROBABILITY] if with_probability else [])
    definition = DataDefinition(numerical_columns=numeric)
    items = [DataDriftPreset(columns=columns)] + ([ValueDrift(column=PROBABILITY)] if with_probability else [])
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)  # Evidently divides by a zero count on all-null stats
        return Report(items, include_tests=True).run(
            current_data=Dataset.from_pandas(current[numeric].astype("float64"), data_definition=definition),
            reference_data=Dataset.from_pandas(reference[numeric].astype("float64"), data_definition=definition))


def read_results(snapshot, columns: list[str]) -> tuple[list[str], dict | None]:
    """The drifted columns (Evidently's failed per-column tests) and the probability's test, from the
    snapshot. The count is checked against Evidently's own DriftedColumnsCount."""
    content = snapshot.dict()
    by_id = {m["id"]: m for m in content["metrics"]}
    drifted, probability, counted = set(), None, None
    for item in content["metrics"]:
        if item["config"]["type"].endswith("DriftedColumnsCount"):
            counted = int(item["value"]["count"])
    for test in content["tests"]:
        params = (test.get("metric_config") or {}).get("params") or {}
        if not params.get("type", "").endswith("ValueDrift"):
            continue
        column = params["column"]
        failed = test["status"] == "FAIL"
        if column == PROBABILITY:
            value = by_id[test["metric_config"]["metric_id"]]["value"]
            probability = {"detected": failed, "score": float(value), "method": params["method"]}
        elif failed:
            drifted.add(column)
    if counted is None or counted != len(drifted):
        raise ContractError(f"Evidently counted {counted} drifted columns, its column tests {len(drifted)}")
    return [name for name in columns if name in drifted], probability


def drift(bucket: Path, today: date, model_dir: Path) -> tuple[dict, object | None]:
    """drift.json's content and Evidently's snapshot (None when nothing was compared)."""
    manifest = read(Path(bucket) / LATEST_MANIFEST, "manifest")
    if manifest is None:
        return {"skipped": "no manifest in the bucket yet"}, None
    forecasts = data.forecast_paths(bucket)
    if not forecasts:
        return {"skipped": "no forecast file in the bucket yet"}, None

    inputs = data.model_inputs()
    newest = max(forecasts)
    days = current_dates(newest)
    current, missing = current_rows(bucket, days, inputs)
    dates = reference_dates(days)
    reference = reference_rows(bucket, manifest, dates, inputs)
    facts = {"current": {"first": days[0].isoformat(), "last": newest.isoformat(), "rows": len(current),
                         "dates_without_rows": missing},
             "reference": {"first_year": REFERENCE_FIRST_YEAR, "dates": len(dates), "rows": len(reference),
                           "features_manifest": manifest["as_of"]}}
    if current.empty or reference.empty:
        empty = "current" if current.empty else "reference"
        return {"share": metric(None, NO_DATA), "drifted_features": [],
                "prediction_drift": {"detected": False, "score": None, "method": NOT_RUN},
                "why_no_data": f"no {empty} rows to compare", **facts}, None

    run_id = str(data.read_forecast(forecasts[newest])["model_run_id"].iloc[0])
    served = model.load(model_dir, run_id)
    reference = reference.copy()
    reference[PROBABILITY] = model.probabilities(served, reference)
    fitted = reference["date"] <= served.train_end  # the days the served model was trained on
    reference.loc[fitted, PROBABILITY] = float("nan")
    facts["reference"]["probability_rows"] = int((~fitted).sum())
    facts["reference"]["probability_after"] = served.train_end.isoformat()

    day_level = [name for name in data.day_level_inputs() if name in inputs]
    current, reference = one_value_per_date(current, day_level), one_value_per_date(reference, day_level)
    facts["day_level_features"] = day_level

    tested = [name for name in inputs if current[name].notna().any() and reference[name].notna().any()]
    untested = [name for name in inputs if name not in tested]
    with_probability = bool(current[PROBABILITY].notna().any() and reference[PROBABILITY].notna().any())
    snapshot = evidently_report(current, reference, tested, with_probability)
    drifted, probability = read_results(snapshot, tested)
    if probability is None:
        probability = {"detected": False, "score": None, "method": NOT_RUN}
    return {"share": metric(len(drifted) / len(inputs)), "drifted_features": drifted,
            "prediction_drift": probability, "untested_features": untested,
            "model": {"run_id": run_id, "threshold": served.threshold}, **facts}, snapshot


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Drift of the last 14 forecast dates with Evidently (#169).")
    parser.add_argument("--bucket", required=True, help="local copy of the data bucket's layout")
    parser.add_argument("--today", required=True, help="today's Boston date, YYYY-MM-DD")
    parser.add_argument("--model", required=True, help="the folder deploy.py --keep wrote (model.joblib, metadata.json)")
    parser.add_argument("--out", required=True, help="folder for drift.json and drift.html")
    args = parser.parse_args(argv)
    out = Path(args.out)
    try:
        content, snapshot = drift(Path(args.bucket), date.fromisoformat(args.today), Path(args.model))
        out.mkdir(parents=True, exist_ok=True)
        if snapshot is not None:
            snapshot.save_html(str(out / "drift.html"))
        (out / "drift.json").write_text(json.dumps(content, indent=2) + "\n", encoding="utf-8")
    except (ValueError, OSError, KeyError, ContractError) as exc:
        print(f"drift failed: {exc}", file=sys.stderr)
        return 2
    if "skipped" in content:
        print(f"drift: {content['skipped']}; compared nothing")
        return 0
    share = content["share"]["value"]
    print(f"drift: {content['current']['rows']} current rows against {content['reference']['rows']} reference rows; "
          f"share {share if share is not None else 'null (' + content['share']['reason'] + ')'}, "
          f"drifted {content['drifted_features'] or 'none'}, prediction drift {content['prediction_drift']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
