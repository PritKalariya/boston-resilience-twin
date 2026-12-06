"""The served model, loaded to score the drift reference rows (#169).

The workflow downloads the version that made the newest forecast with Serving/scripts/deploy.py --dry-run
--version <id> --keep <dir>, which checks every file against the sha256 the registry's metadata.json lists
and writes model.joblib and metadata.json into one folder. Unpickling runs arbitrary code, so this module
checks again before it loads, as Serving/src/serving/model_store.py does:

1. model.joblib's sha256 is the one metadata.json lists.
2. metadata.json's mlflow_run_id is the forecasts' model_run_id: the folder is the model that issued them.
3. After joblib.load, the embedded threshold equals metadata.json's, and the object has predict_proba and
   the input names it was fitted on.

It also reads the version's train window, `windows.train.end` in metadata.json (registry.py push): drift
leaves the reference days the model was fitted on out of the probability test (ADR-045 decision 5).

Scoring is the reload check's path (step_reload_check.py): predict_proba on a frame of the model's own
input columns, probability = column 1.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import date
from pathlib import Path

import numpy as np

from monitoring.contracts import ContractError

MODEL_FILE = "model.joblib"
METADATA_FILE = "metadata.json"


@dataclass(frozen=True)
class Model:
    estimator: object
    features: tuple[str, ...]
    threshold: float
    run_id: str
    train_end: date


def train_end(metadata: dict) -> date:
    """The last day of the version's train window (metadata.json windows.train.end)."""
    end = ((metadata.get("windows") or {}).get("train") or {}).get("end")
    try:
        return date.fromisoformat(str(end))
    except ValueError:
        raise ContractError(f"{METADATA_FILE} records no train window end (windows.train.end is {end!r})") from None


def load(folder: Path, run_id: str) -> Model:
    folder = Path(folder)
    try:
        metadata = json.loads((folder / METADATA_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ContractError(f"{folder / METADATA_FILE}: not readable JSON ({exc})") from None
    expected = ((metadata.get("files") or {}).get(MODEL_FILE)) if isinstance(metadata, dict) else None
    if not isinstance(expected, str):
        raise ContractError(f"{METADATA_FILE} lists no sha256 for {MODEL_FILE}")
    try:
        actual = "sha256:" + hashlib.sha256((folder / MODEL_FILE).read_bytes()).hexdigest()
    except OSError as exc:
        raise ContractError(f"{folder / MODEL_FILE}: {exc}") from None
    if actual != expected:
        raise ContractError(f"{MODEL_FILE} is {actual}, but {METADATA_FILE} lists {expected}")
    last_train_day = train_end(metadata)
    if metadata.get("mlflow_run_id") != run_id:
        raise ContractError(f"the model folder is run {metadata.get('mlflow_run_id')!r}, but the forecasts were "
                            f"issued by run {run_id!r}")

    import joblib

    try:
        estimator = joblib.load(folder / MODEL_FILE)
        features = tuple(str(name) for name in estimator.feature_names_in_)
        embedded = estimator.threshold
        if not callable(getattr(estimator, "predict_proba", None)):
            raise TypeError("the saved object has no predict_proba")
    except Exception as exc:  # a pickle can fail in any way
        raise ContractError(f"{MODEL_FILE} cannot be loaded: {type(exc).__name__}: {exc}") from None
    if embedded != metadata.get("threshold"):
        raise ContractError(f"{METADATA_FILE} threshold {metadata.get('threshold')!r} differs from the model's "
                            f"embedded threshold {embedded!r}")
    return Model(estimator, features, float(embedded), run_id, last_train_day)


def probabilities(model: Model, frame) -> np.ndarray:
    """Surge probabilities, one per row of frame."""
    missing = [name for name in model.features if name not in frame.columns]
    if missing:
        raise ContractError(f"the reference rows lack the model's inputs {missing}")
    return np.asarray(model.estimator.predict_proba(frame[list(model.features)]), dtype="float64")[:, 1]
