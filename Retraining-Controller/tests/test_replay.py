from datetime import date, timedelta

import pandas as pd
import pytest

from monitoring import data
from retraining import replay, thresholds

FIRST = date(2025, 1, 1)


@pytest.fixture
def t(thresholds_file):
    return thresholds.load()


def units():
    groups = data.poverty_groups()
    higher = [u for u, g in groups.items() if g == "higher"][:3]
    lower = [u for u, g in groups.items() if g == "lower"][:3]
    return higher, lower


def rows(days=60, start=date(2024, 12, 1)):
    """Each higher-group unit has a surge every day and is always flagged; each lower-group unit has a surge
    every day and is never flagged. So F1 is 2/3 of perfect and the recall gap is 1."""
    higher, lower = units()
    out = []
    for n in range(days):
        day = start + timedelta(days=n)
        out += [{"unit": u, "date": day, "label": 1, "prediction": 1} for u in higher]
        out += [{"unit": u, "date": day, "label": 1, "prediction": 0} for u in lower]
    return pd.DataFrame(out)


def no_drift(newest):
    return {"share": {"value": 0.0, "reason": None}, "drifted_features": [],
            "prediction_drift": {"detected": False, "score": 0.0, "method": "wasserstein"}}


def test_windows_hold_only_rows_from_the_first_day_on():
    windows, _ = replay.graded_block(rows(), date(2025, 1, 3), FIRST)
    assert windows["30d"]["positives"] == 18  # three days of six units, not the December rows
    assert windows["7d"]["end"] == "2025-01-03"


def test_the_gap_fires_once_and_the_cooldown_blocks_the_days_after(t):
    timeline = replay.replay(rows(), FIRST, date(2025, 1, 25), 0.3435, t, no_drift)
    fired = timeline[timeline["reasons"].str.contains("fairness_gap")]
    assert fired["date"].iloc[0] == "2025-01-04"  # its window ends 2025-01-02: 6 positives a group
    assert timeline.loc[timeline["dispatched"], "date"].tolist() == ["2025-01-04", "2025-01-18"]
    assert timeline["blocked_by_cooldown"].sum() == len(fired) - 2


def test_persistent_drift_needs_its_days_in_a_row(t):
    shares = {date(2025, 1, d): 0.5 for d in (2, 3, 5, 6, 7)}

    def drift_on(newest):
        share = shares.get(newest - timedelta(days=1), 0.0)
        return {**no_drift(newest), "share": {"value": share, "reason": None}}

    clean = rows().assign(prediction=lambda f: f["label"])  # perfect, so only drift can fire
    timeline = replay.replay(clean, FIRST, date(2025, 1, 8), 0.3435, t, drift_on)
    assert timeline.loc[timeline["reasons"] != "", "date"].tolist() == ["2025-01-07"]


def test_the_plot_is_written(t, tmp_path):
    timeline = replay.replay(rows(days=45), FIRST, date(2025, 1, 10), 0.3435, t, no_drift)
    replay.plot(timeline, 0.2435, t, tmp_path / "replay.png")
    assert (tmp_path / "replay.png").stat().st_size > 1000


def test_main_exits_2_without_the_manifest(tmp_path, thresholds_file, capsys):
    code = replay.main(["--bucket", str(tmp_path), "--manifest", "2026-12-04", "--model", str(tmp_path),
                        "--out", str(tmp_path / "out")])
    assert code == 2 and "no manifest 2026-12-04" in capsys.readouterr().err
