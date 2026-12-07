"""The history file of an evening run (#239): forecasts/history.json for the map page's History tab.

The contract is docs/contracts/history-file.md (history/v1). From the labels file the evening's manifest
names, it counts each day from the first day every neighborhood has a label to the manifest's
last_final_label_date:

- the city's snow and ice plus tree requests, all 24 neighborhoods together;
- their usual level, the labels' mean_snow_ice plus mean_tree added over the neighborhoods, to one decimal;
- the neighborhoods in surge (the label's surge, sd_k2_m5 since ADR-027);

and each neighborhood's surge days in each calendar year. It adds the labels up and never applies a rule
itself. Days after last_final_label_date are not final yet and wait for a later evening.

write_history runs in the evening run's write_history task, after write_manifest. It checks that the
manifest on disk is the one write_manifest returned and that labels.parquet is the file the manifest names
(its md5), so the file's data_version says exactly which labels it counts. It checks the file against
docs/contracts/schemas/history-file.schema.json, then writes forecasts/history.json, the one prefix the web
service may read (ADR-038 decision 4), unless the bucket's file has a newer as_of: an older evening, rerun
later, never moves the history back. A lost bucket fails the task (data_bucket.NoBucketAccess).

Run by hand (main), it does the same from an evening's manifest on disk, by default the newest: for the first
file after the merge that adds the task, or an evening whose write_history failed (runbook, "The evening run").
"""

from __future__ import annotations

import argparse
import json
import logging
from datetime import date
from pathlib import Path

import pandas as pd

import live_manifest
from data_bucket import DataBucket

log = logging.getLogger(__name__)

REPO_ROOT = live_manifest.REPO_ROOT
CONTRACT = "history/v1"
PATH = "forecasts/history.json"
SCHEMA = REPO_ROOT / "docs" / "contracts" / "schemas" / "history-file.schema.json"
COLUMNS = ["date", "requests", "usual", "surge_units"]
LABEL_COLUMNS = ["unit", "date", "surge", "rule_id", "requests_snow_ice", "requests_tree", "mean_snow_ice",
                 "mean_tree"]
JSON = "application/json"


class HistoryError(RuntimeError):
    """The history file cannot be built or written as the contract requires."""


def read_labels(path: Path) -> pd.DataFrame:
    return pd.read_parquet(path, columns=LABEL_COLUMNS)


def build(labels: pd.DataFrame, *, as_of: date, last: date, data_version: str) -> dict:
    """The history/v1 document: every day from the first one every neighborhood has a label to last."""
    frame = labels.copy()
    frame["date"] = pd.to_datetime(frame["date"]).dt.normalize()
    units = sorted(frame["unit"].unique())
    labeled = frame.groupby("date")["surge"].apply(lambda surge: surge.notna().all() and len(surge) == len(units))
    if not labeled.any():
        raise HistoryError("no day has a label for every neighborhood")
    first = labeled[labeled].index.min()
    end = pd.Timestamp(last)
    if end < first:
        raise HistoryError(f"the last final day {last} is before the first labeled day {first.date()}")
    frame = frame[(frame["date"] >= first) & (frame["date"] <= end)]

    expected = pd.date_range(first, end, freq="D")
    per_day = frame.groupby("date")["unit"].nunique().reindex(expected, fill_value=0)
    short = per_day[per_day != len(units)]
    if not short.empty:
        raise HistoryError(f"{len(short)} days from {first.date()} to {last} do not have all {len(units)} "
                           f"neighborhoods, the first {short.index[0].date()}")
    unlabeled = frame[frame["surge"].isna() | frame[["mean_snow_ice", "mean_tree"]].isna().any(axis=1)]
    if not unlabeled.empty:
        row = unlabeled.iloc[0]
        raise HistoryError(f"{len(unlabeled)} neighborhood-days after {first.date()} have no label or no usual "
                           f"level, the first {row['unit']} on {row['date'].date()}")
    rules = sorted(frame["rule_id"].unique())
    if len(rules) != 1:
        raise HistoryError(f"the labels hold {len(rules)} surge rules ({', '.join(rules)}); the history needs one")

    frame = frame.assign(
        requests=frame["requests_snow_ice"] + frame["requests_tree"],
        usual=frame["mean_snow_ice"] + frame["mean_tree"],
        in_surge=frame["surge"].astype(bool),
        year=frame["date"].dt.year,
    )
    daily = frame.groupby("date").agg(requests=("requests", "sum"), usual=("usual", "sum"),
                                      surge_units=("in_surge", "sum"))
    days = [[day.strftime("%Y-%m-%d"), int(requests), round(float(usual), 1), int(surge)]
            for day, requests, usual, surge in daily.itertuples()]
    years = list(range(first.year, end.year + 1))
    per_year = frame.pivot_table(index="unit", columns="year", values="in_surge", aggfunc="sum")
    per_year = per_year.reindex(index=units, columns=years, fill_value=0)
    return {
        "contract": CONTRACT,
        "as_of": as_of.isoformat(),
        "data_version": data_version,
        "rule_id": rules[0],
        "first": days[0][0],
        "last": days[-1][0],
        "columns": list(COLUMNS),
        "days": days,
        "years": years,
        "surge_days": [{"unit": unit, "by_year": [int(count) for count in per_year.loc[unit]]} for unit in units],
    }


def validate(doc: dict) -> None:
    from jsonschema import Draft202012Validator, FormatChecker

    schema = json.loads(SCHEMA.read_text(encoding="utf-8"))
    errors = sorted(Draft202012Validator(schema, format_checker=FormatChecker()).iter_errors(doc),
                    key=lambda e: [str(part) for part in e.absolute_path])
    if errors:
        shown = [f"{'/'.join(str(part) for part in e.absolute_path) or 'the file'}: {e.message}" for e in errors[:5]]
        more = f" (and {len(errors) - 5} more)" if len(errors) > 5 else ""
        raise HistoryError(f"the history file breaks its contract ({SCHEMA.name}): " + "; ".join(shown) + more)


def dump(doc: dict) -> bytes:
    """Compact UTF-8 JSON: about 30 bytes a day."""
    return json.dumps(doc, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def publish(bucket: DataBucket, data: bytes, as_of: date) -> bool:
    """Write forecasts/history.json unless the bucket's file names a newer as_of. Returns whether it wrote."""
    current = bucket.read(PATH)
    if current is not None:
        try:
            current_as_of = date.fromisoformat(json.loads(current)["as_of"])
        except (ValueError, KeyError, TypeError):
            log.warning("%s is not a readable history file; replacing it", bucket.uri(PATH))
        else:
            if current_as_of > as_of:
                log.info("%s is of %s, newer than %s; left as it is", bucket.uri(PATH), current_as_of, as_of)
                return False
    bucket.write(PATH, data, JSON)
    return True


def write_history(as_of: date, data_version: str, repo: Path = REPO_ROOT, bucket: DataBucket | None = None) -> dict:
    """Build the evening's history from the labels its manifest names, check it and publish it."""
    manifest_file = live_manifest.forecast_dir(as_of, repo) / "manifest.json"
    if not manifest_file.is_file():
        raise HistoryError(f"no manifest at {manifest_file}; write_manifest writes it first")
    data = manifest_file.read_bytes()
    if live_manifest.data_version(data) != data_version:
        raise HistoryError(f"{manifest_file} is not the manifest write_manifest returned ({data_version})")
    manifest = json.loads(data)
    labels_path = repo / live_manifest.LABELS
    named = manifest["files"]["labels"]["md5"]
    if not labels_path.is_file() or live_manifest.file_md5(labels_path) != named:
        raise HistoryError(f"{labels_path} is not the labels file the manifest names (md5 {named})")

    last = date.fromisoformat(manifest["last_final_label_date"])
    labels = read_labels(labels_path)
    doc = build(labels, as_of=as_of, last=last, data_version=data_version)
    validate(doc)
    bucket = bucket or DataBucket.from_repo(repo)
    written = publish(bucket, dump(doc), as_of)
    log.info("%s %s: %d days, %s to %s", "wrote" if written else "kept the newer", bucket.uri(PATH),
             len(doc["days"]), doc["first"], doc["last"])
    return {"uri": bucket.uri(PATH), "first": doc["first"], "last": doc["last"], "label_rows": len(labels),
            "days": len(doc["days"]), "written": written}


def newest_evening(repo: Path = REPO_ROOT) -> date:
    """The newest evening with a manifest on disk."""
    root = repo / live_manifest.FORECAST_ROOT
    days = sorted(path.parent.name for path in root.glob("????-??-??/manifest.json"))
    if not days:
        raise HistoryError(f"no evening manifest under {root}; write_manifest writes one each evening")
    return date.fromisoformat(days[-1])


def main(argv: list[str] | None = None) -> None:
    """Write the history file by hand from an evening's manifest on disk, with write_history's checks."""
    parser = argparse.ArgumentParser(description="Write forecasts/history.json from an evening's manifest on disk.")
    parser.add_argument("--as-of", type=date.fromisoformat,
                        help="the evening, YYYY-MM-DD (default: the newest manifest on disk)")
    parser.add_argument("--repo", type=Path, default=REPO_ROOT, help="repository root (default: this checkout)")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    try:
        as_of = args.as_of or newest_evening(args.repo)
        manifest_file = live_manifest.forecast_dir(as_of, args.repo) / "manifest.json"
        if not manifest_file.is_file():
            raise HistoryError(f"no manifest at {manifest_file}; write_manifest writes it first")
        result = write_history(as_of, live_manifest.data_version(manifest_file.read_bytes()), repo=args.repo)
    except HistoryError as e:
        raise SystemExit(f"history_file: {e}") from None
    print(json.dumps(result))


if __name__ == "__main__":
    main()
