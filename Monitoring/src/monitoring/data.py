"""The files grading and drift read from the local copy of the bucket (#169).

- Forecast files, `forecasts/<forecast_date>.parquet` (docs/contracts/forecast-file.md), checked for the
  contract's metadata and the rules a grader relies on.
- Manifests, `manifests/<as_of>.json` and `latest.json` (docs/contracts/data-manifest.md).
- The DVC files a manifest names (labels, features, forecast rows): the workflow downloads each from its
  `content_path` to the same path under the local bucket, and every read checks the manifest's md5 first,
  so a file is always the one the manifest names.
- The model inputs, their catalog groups and the poverty groups, from the committed config files
  (contracts.repo_file).
- The live data version of a manifest: "sha256:" + the sha256 of its stored bytes (data-manifest.md), the
  value every forecast carries.
"""

from __future__ import annotations

import csv
import hashlib
from datetime import date
from pathlib import Path

import pandas as pd
import pyarrow.parquet as pq

from monitoring.contracts import FORECASTS_DIR, MANIFESTS_DIR, ContractError, local_path, read, repo_file

FORECAST_CONTRACT = b"forecast/v1"
FORECAST_COLUMNS = ["unit", "forecast_date", "as_of", "probability", "prediction", "threshold", "model_version",
                    "model_run_id", "data_version", "issued_at_utc"]
SHARED = ["forecast_date", "as_of", "threshold", "model_version", "model_run_id", "data_version", "issued_at_utc"]
UNITS = 24
GROUPS = ("higher", "lower")  # the poverty groups of poverty_groups.csv; `ungrouped` is in neither
# Catalog groups whose inputs are one value per day, the same for all 24 neighborhoods: the date, the NWS
# alerts, the Logan weather and the Boston tide. The 311 ratios and the static descriptors vary by unit.
DAY_LEVEL_GROUPS = ("calendar", "alerts", "weather", "tides")


def read_forecast(path: Path) -> pd.DataFrame:
    """One forecast file as a frame (dates as datetime.date), after the checks a grade relies on."""
    path = Path(path)
    try:
        table = pq.read_table(path)
    except Exception as exc:  # pyarrow raises several types for a bad file
        raise ContractError(f"{path}: not a readable parquet file ({exc})") from None
    if (table.schema.metadata or {}).get(b"contract") != FORECAST_CONTRACT:
        raise ContractError(f"{path}: no contract=forecast/v1 metadata")
    if table.column_names != FORECAST_COLUMNS:
        raise ContractError(f"{path}: columns {table.column_names}, not {FORECAST_COLUMNS}")
    frame = table.to_pandas()
    if len(frame) != UNITS or frame["unit"].nunique() != UNITS:
        raise ContractError(f"{path}: {len(frame)} rows for {frame['unit'].nunique()} units, not one row per unit")
    for column in SHARED:
        if frame[column].nunique() != 1:
            raise ContractError(f"{path}: rows disagree on {column}")
    flagged = (frame["probability"] >= frame["threshold"]).astype("int8")
    if not (flagged == frame["prediction"].astype("int8")).all():
        raise ContractError(f"{path}: a prediction is not probability >= threshold")
    forecast_date = frame["forecast_date"].iloc[0]
    if path.stem != forecast_date.isoformat():
        raise ContractError(f"{path}: holds forecast_date {forecast_date}, not {path.stem}")
    return frame


def forecast_paths(bucket: Path) -> dict[date, Path]:
    """Every forecast file in the local copy, by forecast date, oldest first."""
    found = {}
    for path in sorted((Path(bucket) / FORECASTS_DIR).glob("*.parquet")):
        try:
            found[date.fromisoformat(path.stem)] = path
        except ValueError:
            raise ContractError(f"{path}: not a forecasts/<YYYY-MM-DD>.parquet name") from None
    return found


def data_version(path: Path) -> str:
    """The live data version of a stored manifest file: "sha256:" + the sha256 of its bytes, as they are
    (data-manifest.md: the file is stored in canonical form, so nothing is re-dumped)."""
    return "sha256:" + hashlib.sha256(Path(path).read_bytes()).hexdigest()


def manifest_of(bucket: Path, as_of: date) -> dict | None:
    """manifests/<as_of>.json, checked against its schema; None when that evening wrote none."""
    manifest = read(Path(bucket) / MANIFESTS_DIR / f"{as_of.isoformat()}.json", "manifest")
    if manifest is not None and manifest["as_of"] != as_of.isoformat():
        raise ContractError(f"manifests/{as_of}.json says as_of {manifest['as_of']}")
    return manifest


def manifest_file(bucket: Path, manifest: dict, name: str) -> Path:
    """The local copy of the manifest's files.<name>, after its md5 matches the manifest's."""
    entry = manifest["files"][name]
    path = local_path(bucket, entry["content_path"])
    if not path.is_file():
        raise ContractError(f"the {name} file of the manifest of {manifest['as_of']} was not downloaded: {path}")
    digest = hashlib.md5(path.read_bytes()).hexdigest()  # noqa: S324 - DVC's content hash, not a security use
    if digest != entry["md5"]:
        raise ContractError(f"{path}: md5 {digest}, but the manifest of {manifest['as_of']} names {entry['md5']}")
    return path


def read_labels(bucket: Path, manifest: dict) -> pd.DataFrame:
    """unit, date (datetime.date) and label (0 or 1) of every labeled neighborhood-day in the manifest's labels."""
    labels = pd.read_parquet(manifest_file(bucket, manifest, "labels"), columns=["unit", "date", "surge"])
    labels = labels[labels["surge"].notna()].copy()
    labels["date"] = pd.to_datetime(labels["date"]).dt.date
    labels["label"] = labels["surge"].astype(bool).astype("int8")
    return labels[["unit", "date", "label"]]


def model_inputs() -> list[str]:
    """The catalog's model inputs (use_in_model = yes), in catalog order, as training reads them."""
    return list(input_groups())


def input_groups() -> dict[str, str]:
    """Each model input's catalog group, in catalog order."""
    with repo_file("feature_catalog.csv").open(encoding="utf-8", newline="") as handle:
        return {row["feature"].strip(): row["group"].strip() for row in csv.DictReader(handle)
                if row["use_in_model"].strip() == "yes"}


def day_level_inputs() -> list[str]:
    """The model inputs that hold one value per day for every neighborhood (DAY_LEVEL_GROUPS)."""
    return [name for name, group in input_groups().items() if group in DAY_LEVEL_GROUPS]


def poverty_groups() -> dict[str, str]:
    """Neighborhood to group (higher, lower or ungrouped), as the gate's bias check reads it."""
    with repo_file("poverty_groups.csv").open(encoding="utf-8", newline="") as handle:
        return {row["neighborhood"]: row["group"] for row in csv.DictReader(handle)}
