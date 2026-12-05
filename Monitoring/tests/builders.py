"""A synthetic local copy of the data bucket for the grade, drift, output and metrics tests (#169).

Everything is generated, nothing is read from the real bucket:
- `manifests/<as_of>.json` in the contract's canonical form, and `latest.json` byte-identical to the newest,
  each naming DVC files that exist under `dvc/files/md5/` with their true md5 and size;
- `forecasts/<forecast_date>.parquet` with the contract's Arrow schema and `contract=forecast/v1` metadata;
- the labels and features files (one row per neighborhood and day from 2024-01-01) and each evening's
  forecast rows;
- a model folder like the one `deploy.py --keep` writes: a FixedThresholdClassifier over a frozen LightGBM
  model in model.joblib, and metadata.json with its sha256, threshold and MLflow run id.

The `outcome` and `label` hooks fix each row's prediction and label, so a test knows every count.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from functools import cache
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from monitoring import data

BUCKET = "gs://boston-resilience-twin-data"
RUN_ID = "0123456789abcdef0123456789abcdef"
VERSION = "3"
THRESHOLD = 0.3
FIRST_DAY = date(2024, 1, 1)
INTEGER_INPUTS = ("day_of_week", "month", "day_of_year", "alert_snow_ice_count", "alert_snow_ice_warning",
                  "alert_tree_count", "alert_tree_warning", "alert_flooding_count", "alert_flooding_warning")

FORECAST_SCHEMA = pa.schema([
    ("unit", pa.string()), ("forecast_date", pa.date32()), ("as_of", pa.date32()), ("probability", pa.float64()),
    ("prediction", pa.int8()), ("threshold", pa.float64()), ("model_version", pa.string()),
    ("model_run_id", pa.string()), ("data_version", pa.string()), ("issued_at_utc", pa.timestamp("us", tz="UTC")),
], metadata={b"contract": b"forecast/v1"})


@cache
def units() -> list[str]:
    return sorted(data.poverty_groups())


@cache
def inputs() -> tuple[str, ...]:
    return tuple(data.model_inputs())


def stable(*parts) -> int:
    """A hash that is the same in every process (Python's str hash is not)."""
    return int(hashlib.sha256("|".join(map(str, parts)).encode()).hexdigest()[:8], 16)


def canonical(obj: dict) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


@cache
def day_level() -> frozenset[str]:
    return frozenset(data.day_level_inputs())


def input_values(day: date, unit: str, shift: float = 0.0) -> dict:
    """Deterministic inputs for one neighborhood-day: the calendar columns follow the date; the other day-level
    inputs (alerts, weather, tide) are drawn from a generator seeded by the calendar date alone, so all 24
    units share them, as live rows do, and every year has the same climate on that date (no drift without a
    shift); the rest from one seeded by the day and unit. `shift` moves the weather inputs (to make drift)."""
    rng, rng_day = np.random.default_rng(stable(day, unit)), np.random.default_rng(stable(day.month, day.day))
    row = {}
    for name in inputs():
        source = rng_day if name in day_level() else rng
        if name == "day_of_week":
            row[name] = day.weekday()
        elif name == "month":
            row[name] = day.month
        elif name == "day_of_year":
            row[name] = day.timetuple().tm_yday
        elif name in INTEGER_INPUTS:
            row[name] = int(source.integers(0, 3))
        elif name.startswith("wx_"):
            row[name] = float(source.normal(5.0 + shift, 2.0))
        else:
            row[name] = float(source.normal(1.0, 0.5))
    return row


def frame_types(frame: pd.DataFrame) -> pd.DataFrame:
    for name in inputs():
        frame[name] = frame[name].astype("int64" if name in INTEGER_INPUTS else "float64")
    return frame


@dataclass
class Bucket:
    root: Path
    manifests: dict = field(default_factory=dict)

    def dvc(self, payload: bytes) -> dict:
        digest = hashlib.md5(payload).hexdigest()  # noqa: S324 - DVC's content hash
        uri = f"{BUCKET}/dvc/files/md5/{digest[:2]}/{digest[2:]}"
        path = self.root / uri.removeprefix(BUCKET + "/")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(payload)
        return {"md5": digest, "size_bytes": len(payload), "content_path": uri}

    def parquet_bytes(self, frame: pd.DataFrame) -> bytes:
        sink = pa.BufferOutputStream()
        pq.write_table(pa.Table.from_pandas(frame, preserve_index=False), sink)
        return sink.getvalue().to_pybytes()

    def labels_and_features(self, last: date, label=None, shift=None) -> tuple[dict, dict]:
        """labels.parquet and features.parquet from FIRST_DAY to last. label(unit, day) -> 0, 1 or None;
        shift(day) -> the weather shift of that day's features (default 0)."""
        rows, labels = [], []
        day = FIRST_DAY
        while day <= last:
            for unit in units():
                rows.append({"unit": unit, "date": pd.Timestamp(day), **input_values(day, unit, shift(day) if shift else 0.0)})
                value = label(unit, day) if label else int(stable(unit, day) % 17 == 0)
                labels.append({"unit": unit, "date": pd.Timestamp(day), "surge": None if value is None else bool(value)})
            day += timedelta(days=1)
        labels_frame = pd.DataFrame(labels)
        labels_frame["surge"] = labels_frame["surge"].astype("boolean")
        return (self.dvc(self.parquet_bytes(labels_frame)), self.dvc(self.parquet_bytes(frame_types(pd.DataFrame(rows)))))

    def forecast_rows(self, as_of: date, shift: float = 0.0, blank: tuple[str, ...] = ()) -> dict:
        """The rows sent to /predict for as_of + 1; the `blank` inputs are null in every row."""
        day = as_of + timedelta(days=1)
        frame = pd.DataFrame([{"unit": unit, "forecast_date": day, "as_of": as_of, **input_values(day, unit, shift)}
                              for unit in units()])
        frame = frame_types(frame)
        for name in blank:
            frame[name] = float("nan")
        return self.dvc(self.parquet_bytes(frame))

    def manifest(self, as_of: date, labels: dict, features: dict, rows: dict) -> bytes:
        content = {"contract": "manifest/v1", "as_of": as_of.isoformat(),
                   "created_at_utc": f"{as_of.isoformat()}T23:31:42Z", "vm_git_commit": "a" * 40,
                   "dag_run_id": f"scheduled__{as_of.isoformat()}T23:00:00+00:00",
                   "files": {"labels": labels, "features": features, "forecast_rows": rows},
                   "feature_catalog_sha256": "b" * 64,
                   "last_final_label_date": (as_of - timedelta(days=3)).isoformat()}
        payload = canonical(content)
        folder = self.root / "manifests"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / f"{as_of.isoformat()}.json").write_bytes(payload)
        self.manifests[as_of] = payload
        (folder / "latest.json").write_bytes(self.manifests[max(self.manifests)])
        return payload

    def forecast(self, forecast_date: date, manifest_bytes: bytes, outcome=None, version: str = VERSION,
                 run_id: str = RUN_ID, threshold: float = THRESHOLD) -> Path:
        """forecasts/<forecast_date>.parquet. outcome(unit) -> prediction 0 or 1 sets the probability on the
        right side of the threshold; by default a few units are flagged."""
        rows = []
        for n, unit in enumerate(units()):
            flagged = outcome(unit) if outcome else int(n % 6 == 0)
            probability = threshold + 0.2 if flagged else threshold / 3
            rows.append({"unit": unit, "forecast_date": forecast_date, "as_of": forecast_date - timedelta(days=1),
                         "probability": probability, "prediction": flagged, "threshold": threshold,
                         "model_version": version, "model_run_id": run_id,
                         "data_version": "sha256:" + hashlib.sha256(manifest_bytes).hexdigest(),
                         "issued_at_utc": datetime(forecast_date.year, forecast_date.month, forecast_date.day,
                                                   tzinfo=timezone.utc) - timedelta(hours=1)})
        table = pa.Table.from_pylist(rows, schema=FORECAST_SCHEMA)
        path = self.root / "forecasts" / f"{forecast_date.isoformat()}.parquet"
        path.parent.mkdir(parents=True, exist_ok=True)
        pq.write_table(table, path)
        return path


def live_bucket(root: Path, first: date, last: date, label=None, outcome=None, shift=None, live_shift: float = 0.0,
                skip_manifests: tuple[date, ...] = (), blank: tuple[str, ...] = ()) -> Bucket:
    """A bucket with one evening per forecast date from first to last: its manifest (the evening before) and
    its forecast file. The labels and features run to the newest evening's as_of minus 1 (provisional days
    included). outcome(unit, forecast_date) -> prediction; label(unit, day) -> label."""
    bucket = Bucket(Path(root))
    labels, features = bucket.labels_and_features(last - timedelta(days=2), label=label, shift=shift)
    day = first
    while day <= last:
        as_of = day - timedelta(days=1)
        if as_of not in skip_manifests:
            payload = bucket.manifest(as_of, labels, features, bucket.forecast_rows(as_of, live_shift, blank))
        else:
            payload = b"{}"
        bucket.forecast(day, payload, (lambda unit, d=day: outcome(unit, d)) if outcome else None)
        day += timedelta(days=1)
    return bucket


FIXED_TRAIN_END = date(2023, 12, 31)  # the fixed split's train window (ADR-003): 2015 to 2023


def model_folder(folder: Path, run_id: str = RUN_ID, threshold: float = THRESHOLD, train_end: date = FIXED_TRAIN_END,
                 data_version: str = "sha256:" + "c" * 64) -> Path:
    """model.joblib (FixedThresholdClassifier over a frozen LightGBM model, fitted on the model inputs) and
    metadata.json, as deploy.py --keep writes them: the sha256, threshold, MLflow run id, train window and
    training data version."""
    import joblib
    from lightgbm import LGBMClassifier
    from sklearn.frozen import FrozenEstimator
    from sklearn.model_selection import FixedThresholdClassifier

    names = list(inputs())
    rng = np.random.default_rng(0)
    rows = frame_types(pd.DataFrame([input_values(FIRST_DAY + timedelta(days=int(n % 400)), units()[n % 24])
                                     for n in range(600)]))
    label = (rows["wx_precip_mm"] + rng.normal(0, 1, len(rows)) > 6).astype(int)
    booster = LGBMClassifier(n_estimators=10, num_leaves=4, min_child_samples=5, verbose=-1, random_state=0)
    booster.fit(rows[names], label)
    saved = FixedThresholdClassifier(FrozenEstimator(booster), threshold=threshold)
    saved.fit(rows[names], label)
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    joblib.dump(saved, folder / "model.joblib")
    digest = "sha256:" + hashlib.sha256((folder / "model.joblib").read_bytes()).hexdigest()
    windows = {"train": {"start": "2015-01-01", "end": train_end.isoformat()}}
    (folder / "metadata.json").write_text(json.dumps({"files": {"model.joblib": digest}, "threshold": threshold,
                                                      "mlflow_run_id": run_id, "windows": windows,
                                                      "data_version": data_version}), encoding="utf-8")
    return folder
