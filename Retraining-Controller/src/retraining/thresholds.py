"""The frozen thresholds file (Retraining-Controller/config/thresholds.yaml) and its sha256.

The image holds the file at /app/config/thresholds.yaml, a checkout at Retraining-Controller/config/.
RETRAINING_THRESHOLDS overrides both. A decision names the file by the sha256 of its bytes as read
(retrain-decision.md), so the hash and the values always come from the same read.
"""

from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass
from pathlib import Path

import yaml

IN_IMAGE = Path("/app/config/thresholds.yaml")
IN_REPO = Path("Retraining-Controller/config/thresholds.yaml")


class ThresholdsError(ValueError):
    pass


@dataclass(frozen=True)
class Thresholds:
    f1_margin: float
    f1_min_positives: int
    drift_share: float
    drift_days: int
    fairness_gap: float
    fairness_min_group_positives: int
    cooldown_days: int
    alert_drift_share: float
    sha256: str

    def f1_floor(self, validation_f1: float) -> float:
        return round(validation_f1 - self.f1_margin, 4)


def path() -> Path:
    override = os.environ.get("RETRAINING_THRESHOLDS", "").strip()
    if override:
        return Path(override)
    candidates = [IN_IMAGE] + [parent / IN_REPO for parent in Path(__file__).resolve().parents]
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    raise FileNotFoundError(f"no thresholds file at {IN_IMAGE} or {IN_REPO}: set RETRAINING_THRESHOLDS")


def number(section: dict, key: str, kind: type, low: float, high: float | None = None):
    value = section.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or (kind is int and not isinstance(value, int)):
        raise ThresholdsError(f"{key} must be {'an integer' if kind is int else 'a number'}, not {value!r}")
    if value < low or (high is not None and value > high):
        raise ThresholdsError(f"{key} is {value}, outside {low} to {high if high is not None else 'any'}")
    return kind(value)


def load(file: Path | None = None) -> Thresholds:
    file = Path(file) if file else path()
    raw = file.read_bytes()
    try:
        content = yaml.safe_load(raw)
        f1, drift, fairness = content["f1_decay"], content["drift"], content["fairness"]
        cooldown, alerts = content["cooldown_days"], content["alerts"]
    except (yaml.YAMLError, TypeError, KeyError) as exc:
        raise ThresholdsError(f"{file}: not a thresholds file ({type(exc).__name__}: {exc})") from None
    return Thresholds(
        f1_margin=number(f1, "margin", float, 0, 1),
        f1_min_positives=number(f1, "min_positives", int, 5),
        drift_share=number(drift, "share", float, 0, 1),
        drift_days=number(drift, "days", int, 1),
        fairness_gap=number(fairness, "gap", float, 0, 1),
        fairness_min_group_positives=number(fairness, "min_group_positives", int, 5),
        cooldown_days=number({"cooldown_days": cooldown}, "cooldown_days", int, 1),
        alert_drift_share=number(alerts, "drift_share", float, 0, 1),
        sha256=hashlib.sha256(raw).hexdigest(),
    )
