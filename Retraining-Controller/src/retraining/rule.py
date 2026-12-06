"""The retraining rule (#170, ADR-007 as amended): which reasons a day's monitoring output gives to retrain.

- f1_decay: the 30-day F1 is below the served model's validation F1 minus the margin, with at least
  min_positives positives in the window. Off-season windows hold a handful of surge days and the F1 of a
  handful is mostly 0, so the minimum is what keeps the rule from firing all summer.
- drift_persistent: drift.share at or above the share on each of the last `days` monitoring dates, today
  included. A missing day or a null share breaks the run.
- fairness_gap: the 30-day recall gap above the gap, with at least min_group_positives in each group.

A null metric never gives a reason (retrain-decision.md, "A decision made on a sparse monitoring output").
"""

from __future__ import annotations

from datetime import date, timedelta

from retraining.thresholds import Thresholds

REASONS = ("f1_decay", "drift_persistent", "fairness_gap")


def value(block: dict) -> float | None:
    return (block or {}).get("value")


def f1_decay(output: dict, validation_f1: float | None, t: Thresholds) -> bool:
    window = output["windows"]["30d"]
    f1 = value(window["f1"])
    if f1 is None or validation_f1 is None or window["positives"] < t.f1_min_positives:
        return False
    return f1 < t.f1_floor(validation_f1)


def drift_persistent(today: date, outputs: dict[date, dict], t: Thresholds) -> bool:
    for offset in range(t.drift_days):
        output = outputs.get(today - timedelta(days=offset))
        share = value(output["drift"]["share"]) if output else None
        if share is None or share < t.drift_share:
            return False
    return True


def fairness_gap(output: dict, t: Thresholds) -> bool:
    fairness = output["fairness"]
    gap = value(fairness["gap"])
    if gap is None:
        return False
    enough = all(fairness["groups"][g]["positives"] >= t.fairness_min_group_positives for g in ("higher", "lower"))
    return enough and gap > t.fairness_gap


def reasons(today: date, outputs: dict[date, dict], validation_f1: float | None, t: Thresholds) -> list[str]:
    """outputs holds today's monitoring output and the earlier ones the drift test reads, by date."""
    output = outputs[today]
    fired = {"f1_decay": f1_decay(output, validation_f1, t),
             "drift_persistent": drift_persistent(today, outputs, t),
             "fairness_gap": fairness_gap(output, t)}
    return [name for name in REASONS if fired[name]]


def decision(today: date, found: list[str], t: Thresholds, source: str = "live") -> dict:
    """A retrain-decision/v1 file. A retrain opens a cooldown of cooldown_days; the dispatch rule reads it
    (Monitoring/src/monitoring/dispatch.py), so the rule itself never looks at earlier decisions."""
    retrain = bool(found)
    return {"contract": "retrain-decision/v1", "date": today.isoformat(), "retrain": retrain,
            "reasons": list(found), "source": source, "forced": False,
            "cooldown_until": (today + timedelta(days=t.cooldown_days)).isoformat() if retrain else None,
            "thresholds_sha256": t.sha256}
